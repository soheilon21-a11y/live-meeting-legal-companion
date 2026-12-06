"""Paired comparison of two LexEval runs using identical sample IDs.

Comparison is case-level (not aggregate-only). Dataset-version or metric-definition
mismatches are treated as *incompatible*; model/prompt/retrieval/chunking
differences are recorded as *experimental factors*, not errors. Improvement or
regression claims are only allowed for a compatible, calibrated baseline.
"""

from __future__ import annotations

from typing import Any

REQUIRES_HUMAN_REVIEW = "requires_human_review"


def _value_rank(value: Any) -> float | None:
    """Return a numeric rank for a metric value, or ``None`` if unevaluable.

    ``True`` > ``False``, numeric values order numerically. ``None`` and
    ``"requires_human_review"`` are unevaluable.
    """
    if value is True:
        return 1.0
    if value is False:
        return 0.0
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return float(value)
    return None


def _compare_outcome(base_value: Any, candidate_value: Any) -> str:
    base_rank = _value_rank(base_value)
    cand_rank = _value_rank(candidate_value)
    if base_rank is None or cand_rank is None:
        return "unevaluable"
    if cand_rank > base_rank:
        return "improved"
    if cand_rank < base_rank:
        return "regressed"
    return "unchanged"


def _metric_versions(run: dict) -> dict:
    versions: dict[str, Any] = {}
    for name, agg in (run.get("metrics") or {}).items():
        all_agg = agg.get("all") if isinstance(agg, dict) else None
        if isinstance(all_agg, dict):
            versions[name] = all_agg.get("version")
    return versions


def _aggregate_value(run: dict, name: str) -> Any:
    agg = (run.get("metrics") or {}).get(name) or {}
    all_agg = agg.get("all") if isinstance(agg, dict) else None
    return all_agg.get("value") if isinstance(all_agg, dict) else None


def experimental_factor_diffs(base: dict, candidate: dict) -> list[str]:
    """Record model/prompt/retrieval/chunking differences as experimental factors."""
    diffs: list[str] = []
    bm = base.get("run_metadata") or {}
    cm = candidate.get("run_metadata") or {}
    for key, label in (
        ("model_name", "model"),
        ("model_revision", "model revision"),
        ("prompt_id", "prompt"),
        ("prompt_hash", "prompt hash"),
        ("embedding_model", "embedding model"),
        ("chunk_size", "chunk size"),
        ("chunk_overlap", "chunk overlap"),
        ("top_k", "top-k"),
        ("temperature", "temperature"),
    ):
        if bm.get(key) != cm.get(key):
            diffs.append(f"{label}: {bm.get(key)!r} -> {cm.get(key)!r}")
    return diffs


def compare_runs(
    base: dict,
    candidate: dict,
    baseline_calibration_status: str | None = None,
) -> dict:
    """Compare ``candidate`` against ``base`` on identical sample IDs.

    Returns a structured comparison with per-metric, per-case outcomes and
    per-language counts. ``claims_allowed`` is True only when the comparison is
    compatible *and* the baseline is calibrated.
    """
    reasons: list[str] = []
    if baseline_calibration_status == "uncalibrated":
        return {
            "compatible": True,
            "incompatibility_reasons": [],
            "claims_allowed": False,
            "baseline_calibration_status": "uncalibrated",
            "note": "uncalibrated baseline: no improvement or regression claims",
            "per_metric": {},
            "per_language": {},
        }

    if base.get("dataset_id") != candidate.get("dataset_id"):
        reasons.append("dataset_id mismatch")
    if base.get("dataset_version") != candidate.get("dataset_version"):
        reasons.append("dataset_version mismatch")
    if _metric_versions(base) != _metric_versions(candidate):
        reasons.append("metric-definition/version mismatch")

    if reasons:
        return {
            "compatible": False,
            "incompatibility_reasons": reasons,
            "claims_allowed": False,
            "baseline_calibration_status": baseline_calibration_status,
        }

    factors = experimental_factor_diffs(base, candidate)
    claims_allowed = baseline_calibration_status in (None, "calibrated")

    base_cases = {c["id"]: c for c in base.get("cases") or []}
    cand_cases = {c["id"]: c for c in candidate.get("cases") or []}

    metric_names: set[str] = set()
    for c in list(base_cases.values()) + list(cand_cases.values()):
        metric_names.update((c.get("metrics") or {}).keys())

    per_metric: dict[str, dict[str, Any]] = {}
    for name in sorted(metric_names):
        buckets = {"improved": [], "regressed": [], "unchanged": [], "missing": [], "unevaluable": []}
        for case_id in sorted(set(base_cases) | set(cand_cases)):
            bm = (base_cases.get(case_id) or {}).get("metrics") or {}
            cm = (cand_cases.get(case_id) or {}).get("metrics") or {}
            if name not in bm or name not in cm:
                buckets["missing"].append(case_id)
                continue
            bv = bm[name].get("value") if isinstance(bm[name], dict) else bm[name]
            cv = cm[name].get("value") if isinstance(cm[name], dict) else cm[name]
            buckets[_compare_outcome(bv, cv)].append(case_id)
        per_metric[name] = {
            "improved": buckets["improved"],
            "regressed": buckets["regressed"],
            "unchanged": buckets["unchanged"],
            "missing": buckets["missing"],
            "unevaluable": buckets["unevaluable"],
            "aggregate_delta": _aggregate_delta(base, candidate, name),
        }

    # Per-language counts (case-metric outcomes).
    per_language: dict[str, dict[str, int]] = {}
    for lang in ("en", "de"):
        counts = {"improved": 0, "regressed": 0, "unchanged": 0, "missing": 0, "unevaluable": 0}
        for case_id in sorted(set(base_cases) | set(cand_cases)):
            b = base_cases.get(case_id) or {}
            c = cand_cases.get(case_id) or {}
            lang_of = b.get("language") or c.get("language")
            if lang_of != lang:
                continue
            bm = b.get("metrics") or {}
            cm = c.get("metrics") or {}
            for name in metric_names:
                if name not in bm or name not in cm:
                    counts["missing"] += 1
                    continue
                bv = bm[name].get("value") if isinstance(bm[name], dict) else bm[name]
                cv = cm[name].get("value") if isinstance(cm[name], dict) else cm[name]
                counts[_compare_outcome(bv, cv)] += 1
        per_language[lang] = counts

    return {
        "compatible": True,
        "incompatibility_reasons": [],
        "claims_allowed": claims_allowed,
        "baseline_calibration_status": baseline_calibration_status,
        "experimental_factors": factors,
        "per_metric": per_metric,
        "per_language": per_language,
    }


def _aggregate_delta(base: dict, candidate: dict, name: str) -> float | None:
    bv = _aggregate_value(base, name)
    cv = _aggregate_value(candidate, name)
    if isinstance(bv, (int, float)) and not isinstance(bv, bool) and isinstance(cv, (int, float)) and not isinstance(cv, bool):
        return float(cv) - float(bv)
    return None
