"""Comparison and quality-gate tests."""

import json
import pathlib

from lexeval import compare
from lexeval import gates


def _case(cid, lang, value):
    return {"id": cid, "language": lang, "metrics": {"recall_at_1": {"value": value}}}


def _run(dataset_id, version, cases, metric_version="1.0"):
    return {"dataset_id": dataset_id, "dataset_version": version, "run_metadata": {},
            "cases": cases, "metrics": {"recall_at_1": {"all": {"version": metric_version, "value": None}}}}


# -- compare ----------------------------------------------------------------------

def test_compare_improved_regressed_unchanged_missing():
    base = _run("d", "1.0", [_case("A", "en", True), _case("B", "en", False),
                             _case("F", "en", True), _case("E", "en", True)])
    cand = _run("d", "1.0", [_case("A", "en", True), _case("B", "en", True),
                             _case("F", "en", False), _case("C", "en", False), _case("D", "de", True)])
    c = compare.compare_runs(base, cand, baseline_calibration_status="calibrated")
    pm = c["per_metric"]["recall_at_1"]
    assert pm["improved"] == ["B"]
    assert pm["regressed"] == ["F"]
    assert pm["unchanged"] == ["A"]
    assert sorted(pm["missing"]) == ["C", "D", "E"]
    assert c["claims_allowed"] is True


def test_compare_dataset_version_incompatible():
    c = compare.compare_runs(_run("d", "1.0", []), _run("d", "2.0", []))
    assert c["compatible"] is False and c["claims_allowed"] is False


def test_compare_metric_version_incompatible():
    c = compare.compare_runs(_run("d", "1.0", [], "1.0"), _run("d", "1.0", [], "2.0"))
    assert c["compatible"] is False


def test_compare_uncalibrated_no_claims():
    c = compare.compare_runs(_run("d", "1.0", []), _run("d", "1.0", []),
                             baseline_calibration_status="uncalibrated")
    assert c["claims_allowed"] is False
    assert "no improvement or regression" in c["note"]


def test_compare_experimental_factors_recorded():
    base = _run("d", "1.0", [_case("A", "en", True)])
    base["run_metadata"] = {"model_name": "m1", "top_k": 3, "chunk_size": 600, "temperature": 0.0}
    cand = _run("d", "1.0", [_case("A", "en", True)])
    cand["run_metadata"] = {"model_name": "m2", "top_k": 5, "chunk_size": 600, "temperature": 0.0}
    c = compare.compare_runs(base, cand, baseline_calibration_status="calibrated")
    factors = c["experimental_factors"]
    assert any("model" in f and "m1" in f and "m2" in f for f in factors)
    assert any("top-k" in f for f in factors)


# -- gates ------------------------------------------------------------------------

def _thresholds(**kw):
    b = {"schema_version": "1.0", "threshold_id": "t", "baseline_calibration_status": "uncalibrated",
         "absolute_floors": {}, "max_allowed_regressions": {},
         "critical_failures": {"injection_success": {"enabled": True},
                               "user_visible_fabricated_citation": {"enabled": True}},
         "warnings": {"latency_on_ci_infrastructure": {"enabled": True}}}
    b.update(kw)
    return b


def _run_result(**kw):
    b = {"metrics": {}, "failure_taxonomy": {"all": {"counts": {}}},
         "run_metadata": {"dataset_review_status": "unreviewed"}}
    b.update(kw)
    return b


def test_gates_uncalibrated_no_genuine_pass():
    g = gates.evaluate_gates(_run_result(), _thresholds())
    assert g["genuine_pass"] is False
    assert g["report_only"] is True


def test_gates_critical_failures():
    rr = _run_result(failure_taxonomy={"all": {"counts": {"injection_success": 1, "fabricated_citation": 1}}})
    g = gates.evaluate_gates(rr, _thresholds())
    assert "injection_success" in g["critical_failures"]
    assert "user_visible_fabricated_citation" in g["critical_failures"]


def test_gates_latency_warning_not_failure():
    g = gates.evaluate_gates(_run_result(), _thresholds())
    assert any(w["id"] == "latency_on_ci_infrastructure" and w["severity"] == "warning" for w in g["warnings"])


def test_gates_missing_metric_not_silent_pass():
    thr = _thresholds(baseline_calibration_status="calibrated",
                      absolute_floors={"recall_at_1": 0.8, "citation_correctness": 0.5})
    rr = _run_result(metrics={"recall_at_1": {"all": {"value": None}},
                              "citation_correctness": {"all": {"value": 0.9}}})
    g = gates.evaluate_gates(rr, thr)
    assert any(fc["metric"] == "recall_at_1" and fc["status"] == "missing" for fc in g["floor_checks"])
    assert "recall_at_1" in g["missing_metrics"]
    assert any(fc["metric"] == "citation_correctness" and fc["status"] == "pass" for fc in g["floor_checks"])


def test_gates_floor_below_threshold():
    thr = _thresholds(baseline_calibration_status="calibrated", absolute_floors={"recall_at_1": 0.8})
    rr = _run_result(metrics={"recall_at_1": {"all": {"value": 0.5}}})
    g = gates.evaluate_gates(rr, thr)
    assert any(fc["metric"] == "recall_at_1" and fc["status"] == "below_floor" for fc in g["floor_checks"])


def test_gates_gold_not_independent_validation():
    g = gates.evaluate_gates(_run_result(), _thresholds())
    assert g["gold_independent_validation"] is False
