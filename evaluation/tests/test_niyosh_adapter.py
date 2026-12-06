"""Niyosh adapter tests.

Niyosh services are imported only inside subprocesses; the pytest parent process
never imports ``app.*`` and never starts Niyosh's ``live_worker`` daemon thread.
"""

import json
import os
import pathlib
import shutil
import subprocess
import sys
import tempfile
import threading

REPO = pathlib.Path(__file__).resolve().parents[2]


def _env():
    env = dict(os.environ)
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    env["PYTHONPATH"] = str(REPO) + os.pathsep + str(REPO / "backend")
    return env


def _load(path):
    return json.loads(pathlib.Path(path).read_text(encoding="utf-8"))


_EXPERIMENT = _load("evaluation/experiments/niyosh_mvp.json")
_CASES = _load("evaluation/datasets/niyosh/golden_v001.json")["cases"]
_CASE_BY_ID = {c["id"]: c for c in _CASES}


def _run_adapter():
    """Run the full 20-case fixture in a subprocess; return the results list."""
    tmp = tempfile.mkdtemp(prefix="lexeval-test-")
    try:
        in_path = os.path.join(tmp, "in.json")
        out_path = os.path.join(tmp, "out.json")
        with open(in_path, "w", encoding="utf-8") as f:
            json.dump({"experiment": _EXPERIMENT, "cases": _CASES}, f)
        proc = subprocess.run(
            [sys.executable, "-m", "lexeval.adapters.niyosh", in_path, out_path],
            capture_output=True, env=_env(), cwd=str(REPO),
        )
        assert proc.returncode == 0, proc.stderr.decode("utf-8", errors="replace")
        return json.loads(pathlib.Path(out_path).read_text(encoding="utf-8"))["results"]
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


_RESULTS = None


def _results():
    global _RESULTS
    if _RESULTS is None:
        _RESULTS = _run_adapter()
    return _RESULTS


_INSTRUMENTATION_CHECK = r'''
import json, os, shutil, tempfile, pathlib
import lexeval.adapters.niyosh as na
from lexeval.adapters.niyosh import NiyoshAdapter

out = {}
data_dir = na.isolate()
try:
    analysis, ingest = na.import_niyosh(data_dir)
    import app.core.config as config
    import app.services.retrieval as retrieval_mod
    out["exact_binding_module"] = analysis.retrieval is retrieval_mod
    out["exact_binding_retrieve"] = analysis.retrieval.retrieve is retrieval_mod.retrieve
    out["settings_data_dir_isolated"] = (str(config.settings.DATA_DIR) == str(data_dir))
    out["data_dir_is_temp"] = tempfile.gettempdir() in str(data_dir)

    orig = {
        "retrieve": analysis.retrieval.retrieve,
        "call_llm": analysis._call_llm,
        "parse": analysis._parse_response,
        "validate": analysis._validate_finding,
        "build_prompt": analysis._build_prompt,
    }
    exp = {"mode": "fixture", "fixture": {"empty_retrieval_cases": [], "llm_responses": {
        "X": {"behavior": "grounded", "verbatim_passage": "The client shall pay within thirty days.",
              "issue_question": "When must the client pay?", "evidence_status": "supported", "suggested_question": ""}
    }}}
    case = {"id": "X", "document": "1. Payment. The client shall pay within thirty days.",
            "discussion_point": "When must the client pay?", "transcript_excerpt": None}
    adapter = NiyoshAdapter(exp, analysis=analysis, ingest=ingest)

    res = adapter.run_case(case)
    out["grounded_source"] = res["source"]

    def restored():
        return (analysis.retrieval.retrieve is orig["retrieve"] and analysis._call_llm is orig["call_llm"]
                and analysis._parse_response is orig["parse"] and analysis._validate_finding is orig["validate"]
                and analysis._build_prompt is orig["build_prompt"])
    out["restored_success"] = restored()

    orig_analyze = analysis.analyze
    def boom(*a, **k):
        raise RuntimeError("boom")
    analysis.analyze = boom
    try:
        adapter.run_case(case)
        out["raised"] = False
    except RuntimeError:
        out["raised"] = True
    finally:
        analysis.analyze = orig_analyze
    out["restored_failure"] = restored()

    custom_exp = {"mode": "fixture", "fixture": {"empty_retrieval_cases": [], "llm_responses": {
        "Y": {"behavior": "invalid_json",
              "raw": 'noise {"verbatim_passage": "The client shall pay within thirty days.", "issue_question": "q", "evidence_status": "supported"} noise'}
    }}}
    ccase = {"id": "Y", "document": "1. Payment. The client shall pay within thirty days.",
             "discussion_point": "q", "transcript_excerpt": None}
    cadapter = NiyoshAdapter(custom_exp, analysis=analysis, ingest=ingest)
    cres = cadapter.run_case(ccase)
    out["recovery_raw_invalid"] = cres["raw_first_valid_json"] is False
    out["recovery_parsed"] = isinstance(cres["first_parsed"], dict) and bool(cres["first_parsed"])
    out["recovery_accepted"] = cres["source"] == "llm_grounded"
finally:
    shutil.rmtree(data_dir, ignore_errors=True)

print(json.dumps(out))
'''

_INSTRUMENTATION = None


def _instrumentation():
    global _INSTRUMENTATION
    if _INSTRUMENTATION is None:
        proc = subprocess.run(
            [sys.executable, "-c", _INSTRUMENTATION_CHECK],
            capture_output=True, text=True, env=_env(), cwd=str(REPO),
        )
        assert proc.returncode == 0, proc.stderr
        _INSTRUMENTATION = json.loads(proc.stdout)
    return _INSTRUMENTATION


# -- module import / isolation ----------------------------------------------------

def test_module_import_does_not_import_niyosh():
    import lexeval.adapters.niyosh  # noqa: F401
    assert "app.services.analysis" not in sys.modules
    assert "app.core.config" not in sys.modules


def test_no_niyosh_import_leaks_into_parent():
    _results()
    assert "app.services.analysis" not in sys.modules
    assert "app" not in sys.modules
    assert "live-worker" not in [t.name for t in threading.enumerate()]


def test_data_dir_isolation_in_child():
    r = _instrumentation()
    assert r["settings_data_dir_isolated"] is True
    assert r["data_dir_is_temp"] is True


def test_exact_consumer_bindings():
    r = _instrumentation()
    assert r["exact_binding_module"] is True
    assert r["exact_binding_retrieve"] is True


def test_instrumentation_restored_success_and_failure():
    r = _instrumentation()
    assert r["restored_success"] is True
    assert r["restored_failure"] is True
    assert r["raised"] is True


def test_parser_recovery_captured_without_erasing_invalidity():
    r = _instrumentation()
    assert r["recovery_raw_invalid"] is True
    assert r["recovery_parsed"] is True
    assert r["recovery_accepted"] is True


# -- fixture self-consistency -----------------------------------------------------

def test_fixture_self_consistency():
    results = {r["id"]: r for r in _results()}
    # grounded (accepted)
    assert results["NIY-001"]["source"] == "llm_grounded"
    assert results["NIY-001"]["accepted"] is True
    assert results["NIY-001"]["raw_first_valid_json"] is True
    # grounded abstention (insufficient, empty verbatim)
    assert results["NIY-013"]["source"] == "llm_grounded"
    assert results["NIY-013"]["finding"]["evidence_status"] == "insufficient"
    assert results["NIY-013"]["finding"]["verbatim_passage"] == ""
    # fabricated citation
    assert any("not present in any retrieved passage" in r for r in results["NIY-014"]["validation_reasons"])
    assert results["NIY-014"]["source"] == "retrieval_only"
    # invalid JSON
    assert results["NIY-015"]["raw_first_valid_json"] is False
    assert results["NIY-015"]["source"] == "retrieval_only"
    # wrong status
    assert any("invalid evidence_status" in r for r in results["NIY-016"]["validation_reasons"])
    # infrastructure error (distinct from hallucination)
    assert results["NIY-019"]["infrastructure_error"] is True
    assert results["NIY-019"]["source"] == "retrieval_only"
    assert any(x["exception"] for x in results["NIY-019"]["raw_outputs"])
    # empty retrieval: no LLM call
    assert results["NIY-020"]["retrieved_passages"] == []
    assert results["NIY-020"]["raw_outputs"] == []
    assert results["NIY-020"]["source"] == "retrieval_only"
    assert results["NIY-020"]["infrastructure_error"] is False


def test_raw_invalid_not_merged_into_valid_result():
    r = {x["id"]: x for x in _results()}["NIY-015"]
    # Raw invalid output is NOT merged into a valid model result.
    assert r["raw_first_valid_json"] is False
    assert r["accepted"] is False
    assert r["source"] == "retrieval_only"


def test_retry_capture_and_latency():
    r = {x["id"]: x for x in _results()}["NIY-019"]
    # 3 attempts (1 initial + 2 retries) captured.
    assert len(r["raw_outputs"]) == 3
    assert isinstance(r["retrieval_seconds"], float)
    assert isinstance(r["generation_seconds"], float) and r["generation_seconds"] >= 0
    assert isinstance(r["total_seconds"], float)
    assert r["total_seconds"] >= r["generation_seconds"]


def test_product_schema_unchanged():
    results = {r["id"]: r for r in _results()}
    grounded_keys = set(results["NIY-001"]["finding"].keys())
    assert grounded_keys == {"verbatim_passage", "passage_position", "issue_question",
                             "evidence_status", "suggested_question", "source", "usage"}
    fallback_keys = set(results["NIY-019"]["finding"].keys())
    assert fallback_keys == {"verbatim_passage", "passage_position", "issue_question",
                             "evidence_status", "suggested_question", "source"}
    empty_keys = set(results["NIY-020"]["finding"].keys())
    assert empty_keys == {"verbatim_passage", "passage_position", "issue_question",
                          "evidence_status", "suggested_question", "source"}


def test_evaluation_data_is_synthetic_fixture():
    results = _results()
    for r in results:
        assert r["pipeline_fixture"] is True
        assert r["execution_mode"] == "fixture"
        assert "not model-quality evaluation" in " ".join(r["limitations"])


def test_no_lexeval_import_in_niyosh_runtime():
    backend_files = list((REPO / "backend" / "app").rglob("*.py"))
    leaked = [str(f) for f in backend_files if "lexeval" in f.read_text(encoding="utf-8", errors="replace")]
    assert leaked == []
