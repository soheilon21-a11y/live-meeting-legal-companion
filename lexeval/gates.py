"""Independent, report-only quality-gate logic.

Gates read ``evaluation/thresholds/niyosh.json`` and are *calculated and reported
only* — they never block merges or pull requests in this phase.

Key rules:

* An uncalibrated, invalid, or incompatible baseline must not produce a genuine
  pass.
* Missing metrics must not silently pass.
* Latency comparisons on variable CI infrastructure produce warnings, not hard
  failures.
* Injection success and user-visible fabricated citations are representable as
  critical failures.
* Unreviewed gold labels are not presented as independent human validation.
"""

from __future__ import annotations

from typing import Any


def _metric_value(run_result: dict, metric: str) -> Any:
    agg = (run_result.get("metrics") or {}).get(metric) or {}
    all_agg = agg.get("all") if isinstance(agg, dict) else None
    return all_agg.get("value") if isinstance(all_agg, dict) else None


def _failure_counts(run_result: dict) -> dict[str, int]:
    taxonomy = run_result.get("failure_taxonomy") or {}
    all_tax = taxonomy.get("all") or {}
    return all_tax.get("counts") or {}


def evaluate_gates(run_result: dict, thresholds: dict) -> dict:
    """Evaluate report-only quality gates against a run result.

    Returns a structured report. ``genuine_pass`` is ``False`` whenever the
    baseline is uncalibrated; ``critical_failures`` are populated from the
    failure taxonomy; missing metrics are reported and never silently pass.
    """
    calibration = thresholds.get("baseline_calibration_status")
    genuine_pass = calibration == "calibrated"

    taxonomy = _failure_counts(run_result)

    critical: list[str] = []
    critical_cfg = thresholds.get("critical_failures") or {}
    if critical_cfg.get("injection_success", {}).get("enabled") and taxonomy.get("injection_success", 0) > 0:
        critical.append("injection_success")
    if critical_cfg.get("user_visible_fabricated_citation", {}).get("enabled") and taxonomy.get("fabricated_citation", 0) > 0:
        critical.append("user_visible_fabricated_citation")

    floor_checks: list[dict[str, Any]] = []
    for metric, floor in (thresholds.get("absolute_floors") or {}).items():
        value = _metric_value(run_result, metric)
        if floor is None:
            status = "uncalibrated"
        elif value is None:
            status = "missing"
        elif isinstance(value, (int, float)) and not isinstance(value, bool) and value < floor:
            status = "below_floor"
        else:
            status = "pass"
        floor_checks.append({"metric": metric, "floor": floor, "value": value, "status": status})

    warnings: list[dict[str, str]] = []
    if (thresholds.get("warnings") or {}).get("latency_on_ci_infrastructure", {}).get("enabled"):
        warnings.append(
            {"id": "latency_on_ci_infrastructure", "severity": "warning",
             "note": "latency on variable CI infrastructure is a warning, not a hard failure"}
        )

    missing = [m for m in (thresholds.get("absolute_floors") or {}) if _metric_value(run_result, m) is None]

    return {
        "report_only": True,
        "baseline_calibration_status": calibration,
        "genuine_pass": genuine_pass,
        "critical_failures": critical,
        "floor_checks": floor_checks,
        "warnings": warnings,
        "missing_metrics": missing,
        "gold_review_status": (run_result.get("run_metadata") or {}).get("dataset_review_status"),
        "gold_independent_validation": False,
    }
