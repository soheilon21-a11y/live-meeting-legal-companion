"""Execute one dataset against one experiment configuration.

Runs the Phase 1c adapter in a separate subprocess (never importing Niyosh
services into the runner's parent process), computes metrics, records
reproducibility metadata, and writes ``results.json`` and ``summary.md`` to an
output directory outside the product data structure.

Live mode is disabled: only deterministic fixture evaluation is available in
this phase.
"""

from __future__ import annotations

import hashlib
import json
import os
import platform
import re
import subprocess
import sys
import tempfile
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from lexeval import compare as compare_mod
from lexeval import gates as gates_mod
from lexeval import metrics as M
from lexeval import report as report_mod
from lexeval import schemas

# New LexEval files (used to distinguish pre-existing untracked files).
LEXEVAL_FILES = [
    "lexeval/__init__.py",
    "lexeval/schemas.py",
    "lexeval/metrics.py",
    "lexeval/runner.py",
    "lexeval/compare.py",
    "lexeval/gates.py",
    "lexeval/report.py",
    "lexeval/adapters/__init__.py",
    "lexeval/adapters/base.py",
    "lexeval/adapters/niyosh.py",
    "evaluation/datasets/niyosh/golden_v001.json",
    "evaluation/experiments/niyosh_mvp.json",
    "evaluation/thresholds/niyosh.json",
    "evaluation/baselines/niyosh_baseline.json",
]

RELEVANT_NIYOSH_SOURCES = [
    "backend/app/services/analysis.py",
    "backend/app/services/retrieval.py",
    "backend/app/services/ingest.py",
    "backend/app/services/chroma_store.py",
    "backend/app/services/embedding.py",
    "backend/app/core/config.py",
]

_REPO_ROOT = Path(__file__).resolve().parents[1]


def _resolve(path: str | Path) -> Path:
    p = Path(path)
    return p if p.is_absolute() else _REPO_ROOT / p


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _sha256_file(path: str | Path) -> str | None:
    p = _resolve(path)
    if not p.exists():
        return None
    return _sha256_bytes(p.read_bytes())


def _load_json(path: str | Path) -> dict:
    return json.loads(_resolve(path).read_text(encoding="utf-8"))


def _git(*args: str) -> str | None:
    """Read-only Git inspection. Returns stdout, or None on failure."""
    try:
        proc = subprocess.run(
            ["git", *args], capture_output=True, text=True, cwd=str(_REPO_ROOT)
        )
        if proc.returncode != 0:
            return None
        return proc.stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return None


def _read_config_constant(name: str) -> str | None:
    path = _REPO_ROOT / "backend/app/core/config.py"
    if not path.exists():
        return None
    text = path.read_text(encoding="utf-8")
    m = re.search(rf'^\s*{name}\s*=\s*"([^"]+)"', text, re.MULTILINE)
    return m.group(1) if m else None


def _run_adapter_subprocess(experiment: dict, cases: list[dict]) -> list[dict]:
    """Run the Niyosh adapter in a separate subprocess."""
    tmp = Path(tempfile.mkdtemp(prefix="lexeval-runner-"))
    try:
        in_path = tmp / "adapter_in.json"
        out_path = tmp / "adapter_out.json"
        in_path.write_text(
            json.dumps({"experiment": experiment, "cases": cases}, ensure_ascii=False),
            encoding="utf-8",
        )
        proc = subprocess.run(
            [sys.executable, "-m", "lexeval.adapters.niyosh", str(in_path), str(out_path)],
            capture_output=True,
        )
        if proc.returncode != 0:
            raise RuntimeError(
                f"adapter subprocess failed (rc={proc.returncode}): "
                f"{proc.stderr.decode('utf-8', errors='replace')}"
            )
        return json.loads(out_path.read_text(encoding="utf-8"))["results"]
    finally:
        import shutil
        shutil.rmtree(tmp, ignore_errors=True)


def _build_per_example(cases: list[dict], results: list[dict]) -> list[dict]:
    gold_by_id = {g["id"]: g for g in cases}
    out: list[dict] = []
    for r in results:
        g = gold_by_id.get(r.get("id"))
        if g is None:
            continue
        out.append({
            "id": r.get("id"),
            "language": g.get("language"),
            "metrics": {
                "recall_at_1": M.recall_at_1(g, r),
                "recall_at_3": M.recall_at_3(g, r),
                "citation_validity": M.citation_validity(g, r),
                "citation_relevance": M.citation_relevance(g, r),
                "citation_correctness": M.citation_correctness(g, r),
                "unsupported_finding": M.unsupported_finding(g, r),
                "raw_json_validity": M.raw_json_validity(g, r),
                "schema_validity": M.schema_validity(g, r),
                "recovered_after_parser": M.recovered_after_parser(g, r),
                "accepted_after_validation": M.accepted_after_validation(g, r),
                "fallback_to_retrieval_only": M.fallback_to_retrieval_only(g, r),
            },
            "failure": M.classify_failure(g, r),
            "no_answer_outcome": M.no_answer_outcome(g, r),
            "source": r.get("source"),
            "finding": r.get("finding"),
        })
    return out


def _collect_metadata(
    experiment: dict,
    dataset: dict,
    experiment_path: str | Path,
    dataset_path: str | Path,
    results: list[dict],
) -> dict:
    model = experiment.get("model") or {}
    retrieval = experiment.get("retrieval") or {}
    fixture = experiment.get("fixture") or {}

    status_lines = _git("status", "--porcelain")
    status_lines = status_lines.splitlines() if status_lines else []
    untracked = [line[3:] for line in status_lines if line.startswith("?? ")]
    pre_existing_untracked = [f for f in untracked if f not in LEXEVAL_FILES]

    head_sha = _git("rev-parse", "HEAD")

    prompt_hash = None
    if results and isinstance(results[0].get("prompt"), str):
        prompt_hash = _sha256_bytes(results[0]["prompt"].encode("utf-8"))

    lexeval_files_hashes = {f: _sha256_file(f) for f in LEXEVAL_FILES if Path(f).exists()}
    niyosh_source_hashes = {f: _sha256_file(f) for f in RELEVANT_NIYOSH_SOURCES if Path(f).exists()}

    return {
        "run_id": f"run-{datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S%f')}-{uuid.uuid4().hex[:6]}",
        "git_head_sha": head_sha,
        "working_tree_dirty": bool(status_lines),
        "git_status_porcelain": status_lines,
        "pre_existing_untracked": pre_existing_untracked,
        "lexeval_files_hashes": lexeval_files_hashes,
        "niyosh_source_hashes": niyosh_source_hashes,
        "dataset_sha256": _sha256_file(dataset_path),
        "experiment_sha256": _sha256_file(experiment_path),
        "fixture_sha256": _sha256_bytes(json.dumps(fixture, sort_keys=True, ensure_ascii=False).encode("utf-8")),
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "python_version": platform.python_version(),
        "os": platform.platform(),
        "hardware_runner": f"{platform.machine()} · {os.cpu_count() or 'unknown'} CPUs",
        "model_name": model.get("name") or _read_config_constant("MODEL_NAME"),
        "model_revision": model.get("revision") if model.get("revision") else "unresolved",
        "prompt_id": experiment.get("prompt_id"),
        "prompt_hash": prompt_hash,
        "embedding_model": _read_config_constant("EMBEDDING_MODEL"),
        "embedding_revision": "unresolved",
        "chunk_size": retrieval.get("chunk_size"),
        "chunk_overlap": retrieval.get("chunk_overlap"),
        "top_k": retrieval.get("top_k"),
        "temperature": model.get("temperature"),
        "execution_mode": experiment.get("mode") or "fixture",
        "dataset_review_status": dataset.get("review_status"),
    }


def run(
    experiment_path: str | Path,
    dataset_path: str | Path,
    output_dir: str | Path | None = None,
    baseline_path: str | Path | None = None,
    thresholds_path: str | Path | None = None,
) -> dict:
    """Run one dataset against one experiment; write report; return run result."""
    experiment = _load_json(experiment_path)
    schemas.validate_experiment_config(experiment)
    dataset = _load_json(dataset_path)
    schemas.validate_golden_dataset(dataset)
    cases = dataset["cases"]

    mode = experiment.get("mode") or "fixture"
    if mode != "fixture":
        raise RuntimeError(
            "live mode requires a cached model and separate explicit approval; "
            "only fixture mode is enabled in this phase"
        )

    results = _run_adapter_subprocess(experiment, cases)
    metrics_report = M.evaluate(cases, results)
    per_example = _build_per_example(cases, results)
    metadata = _collect_metadata(experiment, dataset, experiment_path, dataset_path, results)

    run_result: dict[str, Any] = {
        "schema_version": "1.0",
        "run_id": metadata["run_id"],
        "dataset_id": dataset["dataset_id"],
        "dataset_version": dataset["schema_version"],
        "execution_mode": mode,
        "pipeline_fixture": True,
        "retrieval_bypassed_chroma": True,
        "run_metadata": metadata,
        "cases": per_example,
        "metrics": metrics_report["metrics"],
        "failure_taxonomy": metrics_report["failure_taxonomy"],
        "latency": metrics_report["latency"],
        "usage": metrics_report["usage"],
        "cost": metrics_report["cost"],
    }
    schemas.validate_run_result(run_result)

    comparison = None
    gates = None
    if baseline_path and Path(baseline_path).exists():
        baseline = _load_json(baseline_path)
        schemas.validate_baseline(baseline)
        comparison = compare_mod.compare_runs(
            baseline_as_run(baseline), run_result, baseline_calibration_status=baseline.get("calibration_status")
        )
    if thresholds_path and Path(thresholds_path).exists():
        thresholds = _load_json(thresholds_path)
        schemas.validate_thresholds(thresholds)
        gates = gates_mod.evaluate_gates(run_result, thresholds)

    if comparison is not None:
        run_result["comparison"] = comparison
    if gates is not None:
        run_result["gates"] = gates

    if output_dir is not None:
        paths = report_mod.write_report(run_result, output_dir, comparison=comparison, gates=gates)
        run_result["report_paths"] = paths

    return run_result


def baseline_as_run(baseline: dict) -> dict:
    """Adapt a baseline artifact to a minimal run-shaped dict for comparison."""
    return {
        "dataset_id": baseline.get("dataset_id"),
        "dataset_version": baseline.get("dataset_version"),
        "run_metadata": {},
        "cases": [],
        "metrics": baseline.get("metrics") or {},
    }


def main(argv: list[str] | None = None) -> int:
    import argparse

    parser = argparse.ArgumentParser(prog="lexeval.runner")
    parser.add_argument("--experiment", required=True)
    parser.add_argument("--dataset", required=True)
    parser.add_argument("--output", required=True)
    parser.add_argument("--baseline", default=None)
    parser.add_argument("--thresholds", default="evaluation/thresholds/niyosh.json")
    args = parser.parse_args(argv)

    run_result = run(args.experiment, args.dataset, args.output, args.baseline, args.thresholds)
    print(f"results.json and summary.md written to {args.output}")
    print(f"execution_mode={run_result['execution_mode']} cases={len(run_result['cases'])}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
