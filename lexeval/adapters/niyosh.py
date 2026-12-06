"""Niyosh adapter for LexEval.

This adapter drives the *existing* Niyosh analysis pipeline
(``app.services.analysis.analyze``) without reimplementing it. Instrumentation
is temporary, process-local, and restored in a ``finally`` block.

Niyosh services are imported lazily — never at module import time — so that:

* environment isolation and an isolated ``DATA_DIR`` are established first, and
* importing this module does not import ``app.*``, start Niyosh's ``live_worker``
  daemon thread, or load any model into the importing process.

Execution modes
---------------

* ``fixture`` — deterministic pipeline evaluation. Retrieval is replaced with
  controlled in-memory passages (real chunking, fixed order; Chroma and the
  embedding model are never used) and ``_call_llm`` is replaced with canned
  responses from the experiment configuration. No external inference. Output is
  labeled pipeline/fixture evaluation, never model-quality evaluation.
* ``live`` — real model inference. Not enabled in this phase: it requires a
  cached model and separate explicit approval.
"""

from __future__ import annotations

import json
import os
import shutil
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

from lexeval.adapters.base import BaseAdapter, empty_result


class _SimulatedInfrastructureError(RuntimeError):
    """Raised by the fixture LLM to simulate an infrastructure failure."""


def _backend_dir() -> Path:
    # <repo>/lexeval/adapters/niyosh.py -> parents[2] == <repo>
    return Path(__file__).resolve().parents[2] / "backend"


def isolate(tmp_root: str | None = None) -> Path:
    """Create an isolated temporary ``DATA_DIR`` and prepare the environment.

    Must be called BEFORE importing any Niyosh service. Sets ``DATA_DIR`` (so
    ``app.core.config.settings`` picks up the isolated path), disables Chroma
    telemetry, and puts ``backend/`` on ``sys.path`` for ``app.*`` imports.
    """
    data_dir = Path(tempfile.mkdtemp(prefix="lexeval-niyosh-", dir=tmp_root))
    os.environ["DATA_DIR"] = str(data_dir)
    os.environ["ANONYMIZED_TELEMETRY"] = "False"
    backend = _backend_dir()
    if str(backend) not in sys.path:
        sys.path.insert(0, str(backend))
    return data_dir


def import_niyosh(data_dir: Path):
    """Import Niyosh services after isolation, pinning ``settings.DATA_DIR``.

    Returns ``(analysis, ingest)``. The explicit ``settings.DATA_DIR`` assignment
    is belt-and-suspenders in case ``app.core.config`` was already imported.
    """
    import app.core.config as config
    config.settings.DATA_DIR = Path(data_dir)
    from app.services import analysis, ingest
    return analysis, ingest


def _raw_from_response(resp: dict) -> str:
    """Build the raw JSON string a canned fixture response represents."""
    if resp.get("behavior") == "invalid_json":
        return resp.get("raw") or ""
    obj = {
        "verbatim_passage": resp.get("verbatim_passage", ""),
        "issue_question": resp.get("issue_question", ""),
        "evidence_status": resp.get("evidence_status", "supported"),
    }
    if resp.get("suggested_question") is not None:
        obj["suggested_question"] = resp.get("suggested_question")
    return json.dumps(obj)


class _Capture:
    """Per-case capture state populated by the instrumentation wrappers."""

    def __init__(self) -> None:
        self.retrieved_passages: list[dict] = []
        self.raw_outputs: list[dict] = []
        self.raw_first_valid_json: bool | None = None
        self.first_parsed: Any = None
        self.first_validation_ok: bool | None = None
        self.validation_reasons: list[str] = []
        self.retrieval_seconds: float | None = None
        self.generation_seconds: float = 0.0
        self.total_seconds: float | None = None
        self.infrastructure_error: bool = False
        self.prompt: str | None = None


def _is_valid_json(raw: str | None) -> bool:
    if raw is None:
        return False
    try:
        json.loads(raw)
        return True
    except (ValueError, TypeError):
        return False


class NiyoshAdapter(BaseAdapter):
    """Run Niyosh cases with temporary, process-local instrumentation."""

    def __init__(self, experiment: dict | None = None, analysis=None, ingest=None):
        super().__init__(experiment)
        self._analysis = analysis
        self._ingest = ingest
        self._mode = (self.config.get("mode") or "fixture") if isinstance(self.config, dict) else "fixture"
        fixture = self.config.get("fixture") if isinstance(self.config, dict) else None
        if not isinstance(fixture, dict):
            fixture = {}
        self._llm_responses: dict = fixture.get("llm_responses") or {}
        self._empty_retrieval_cases: set = set(fixture.get("empty_retrieval_cases") or [])

    # -- fixture helpers -----------------------------------------------------

    def _controlled_passages(self, case: dict) -> list[dict]:
        """Real chunking, fixed order; no Chroma, no embedding model."""
        chunks = self._ingest.chunk_text(case.get("document") or "")
        return [
            {"text": chunk, "position": f"passage {i + 1} of {len(chunks)}"}
            for i, chunk in enumerate(chunks)
        ]

    def _make_retrieve(self, cap: _Capture, passages: list[dict]):
        def retrieve(document_id, query, k=None):
            t0 = time.perf_counter()
            try:
                out = list(passages[:k]) if k is not None else list(passages)
            finally:
                cap.retrieval_seconds = time.perf_counter() - t0
            cap.retrieved_passages = list(out)
            return out
        return retrieve

    def _make_call_llm(self, cap: _Capture, response: dict):
        def call_llm(prompt):
            t0 = time.perf_counter()
            try:
                if response.get("behavior") == "infrastructure_error":
                    raise _SimulatedInfrastructureError("simulated infrastructure error")
                raw = _raw_from_response(response)
                usage = None  # fixture: no real model, so no real token usage
                dt = time.perf_counter() - t0
                cap.raw_outputs.append({"raw": raw, "usage": usage, "generation_seconds": dt, "exception": None})
                cap.generation_seconds += dt
                return raw, usage
            except Exception as exc:
                dt = time.perf_counter() - t0
                cap.infrastructure_error = True
                cap.raw_outputs.append({"raw": None, "usage": None, "generation_seconds": dt, "exception": repr(exc)})
                cap.generation_seconds += dt
                raise
        return call_llm

    def _make_parse_response(self, cap: _Capture, orig):
        def parse_response(raw):
            parsed = orig(raw)
            if cap.raw_first_valid_json is None:
                cap.raw_first_valid_json = _is_valid_json(raw)
                cap.first_parsed = parsed
            return parsed
        return parse_response

    def _make_validate_finding(self, cap: _Capture, orig):
        def validate_finding(data, passages):
            ok, reason = orig(data, passages)
            if cap.first_validation_ok is None:
                cap.first_validation_ok = ok
            if not ok:
                cap.validation_reasons.append(reason)
            return ok, reason
        return validate_finding

    def _make_build_prompt(self, cap: _Capture, orig):
        def build_prompt(discussion_point, passages):
            prompt = orig(discussion_point, passages)
            cap.prompt = prompt
            return prompt
        return build_prompt

    # -- main ----------------------------------------------------------------

    def run_case(self, case: dict) -> dict:
        """Run one case with temporary instrumentation (restored in ``finally``)."""
        if self._analysis is None or self._ingest is None:
            raise RuntimeError(
                "Niyosh services not imported; call isolate() then import_niyosh() first"
            )

        analysis = self._analysis
        case_id = case.get("id")
        is_fixture = self._mode == "fixture"
        empty_retrieval = case_id in self._empty_retrieval_cases

        response: dict | None = None
        if is_fixture:
            response = self._llm_responses.get(case_id)
            if not empty_retrieval and response is None:
                raise RuntimeError(
                    f"fixture mode: no llm_response for case {case_id!r} "
                    "(and it is not an empty-retrieval case)"
                )
        else:
            raise RuntimeError(
                "live mode requires a cached model and separate explicit approval; "
                "not available in this phase"
            )

        orig_retrieve = analysis.retrieval.retrieve
        orig_call_llm = analysis._call_llm
        orig_parse = analysis._parse_response
        orig_validate = analysis._validate_finding
        orig_build_prompt = analysis._build_prompt

        cap = _Capture()
        try:
            passages = [] if empty_retrieval else self._controlled_passages(case)
            analysis.retrieval.retrieve = self._make_retrieve(cap, passages)
            analysis._call_llm = self._make_call_llm(cap, response or {})
            analysis._parse_response = self._make_parse_response(cap, orig_parse)
            analysis._validate_finding = self._make_validate_finding(cap, orig_validate)
            analysis._build_prompt = self._make_build_prompt(cap, orig_build_prompt)

            t0 = time.perf_counter()
            finding, mode = analysis.analyze(
                f"lexeval-fixture-{case_id}",
                case.get("discussion_point") or "",
                case.get("transcript_excerpt"),
            )
            cap.total_seconds = time.perf_counter() - t0
        finally:
            analysis.retrieval.retrieve = orig_retrieve
            analysis._call_llm = orig_call_llm
            analysis._parse_response = orig_parse
            analysis._validate_finding = orig_validate
            analysis._build_prompt = orig_build_prompt

        result = empty_result(case_id)
        result["retrieved_passages"] = cap.retrieved_passages
        result["raw_outputs"] = cap.raw_outputs
        result["raw_first_valid_json"] = cap.raw_first_valid_json
        result["first_parsed"] = cap.first_parsed
        result["first_validation_ok"] = cap.first_validation_ok
        result["validation_reasons"] = cap.validation_reasons
        result["accepted"] = mode == "llm_grounded"
        result["source"] = mode
        result["finding"] = finding if isinstance(finding, dict) else None
        result["retrieval_seconds"] = cap.retrieval_seconds
        result["generation_seconds"] = cap.generation_seconds
        result["total_seconds"] = cap.total_seconds
        result["usage"] = finding.get("usage") if isinstance(finding, dict) else None
        result["infrastructure_error"] = cap.infrastructure_error
        result["pipeline_fallback"] = mode == "retrieval_only"
        result["anchor_evaluable"] = True

        # Informational labels (not part of the metric contract).
        result["execution_mode"] = "fixture" if is_fixture else "live"
        result["pipeline_fixture"] = is_fixture
        result["retrieval_bypassed_chroma"] = is_fixture
        result["prompt"] = cap.prompt
        result["limitations"] = []
        if is_fixture:
            result["limitations"].append("pipeline/fixture evaluation; not model-quality evaluation")
            result["limitations"].append(
                "actual Chroma retrieval bypassed: controlled in-memory retrieval with fixed ordering"
            )
            result["limitations"].append("token usage unavailable: fixture mode uses no real model")
        return result


def run_cases(cases: list[dict], experiment: dict | None, tmp_root: str | None = None) -> list[dict]:
    """Set up isolation, run every case, and clean up the temporary ``DATA_DIR``."""
    data_dir = isolate(tmp_root)
    try:
        analysis, ingest = import_niyosh(data_dir)
        adapter = NiyoshAdapter(experiment, analysis=analysis, ingest=ingest)
        return [adapter.run_case(case) for case in cases]
    finally:
        shutil.rmtree(data_dir, ignore_errors=True)


def main(argv: list[str] | None = None) -> int:
    """Subprocess entry point: ``python -m lexeval.adapters.niyosh in.json out.json``.

    ``in.json`` is ``{"experiment": {...}, "cases": [...]}``; ``out.json`` receives
    ``{"results": [...], "fixture": bool, "mode": str}``.
    """
    import argparse

    parser = argparse.ArgumentParser(prog="lexeval.adapters.niyosh")
    parser.add_argument("input_json")
    parser.add_argument("output_json")
    args = parser.parse_args(argv)

    with open(args.input_json, encoding="utf-8") as f:
        payload = json.load(f)
    experiment = payload.get("experiment") or {}
    cases = payload.get("cases") or []

    results = run_cases(cases, experiment)

    with open(args.output_json, "w", encoding="utf-8") as f:
        json.dump(
            {"results": results, "fixture": True, "mode": (experiment or {}).get("mode", "fixture")},
            f,
            indent=2,
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
