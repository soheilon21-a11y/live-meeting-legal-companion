"""Versioned schemas and strict validation for LexEval artifacts.

Phase 1a scope: golden datasets, experiment configurations, run results, and
baselines (plus a lightweight thresholds schema so the threshold file can be
validated too).

Design rules:

* Validation is strict. Invalid data is never silently skipped: every problem
  is reported with a clear, actionable message.
* ``validate_*`` functions raise :class:`ValidationError` (carrying the full
  list of problems) on any failure, and return the (unchanged) input on
  success so callers can compose them.
* Zero denominators and unavailable values are represented as
  ``{"value": None, "reason": "..."}`` (see :func:`null_with_reason`), never as
  a fabricated zero or one.
"""

from __future__ import annotations

from typing import Any

# ---------------------------------------------------------------------------
# Schema versions
# ---------------------------------------------------------------------------

GOLDEN_SCHEMA_VERSION = "1.0"
EXPERIMENT_SCHEMA_VERSION = "1.0"
RUN_RESULT_SCHEMA_VERSION = "1.0"
BASELINE_SCHEMA_VERSION = "1.0"
THRESHOLDS_SCHEMA_VERSION = "1.0"

# ---------------------------------------------------------------------------
# Enumerations
# ---------------------------------------------------------------------------

SUPPORTED_LANGUAGES = frozenset({"en", "de"})

EVIDENCE_STATUSES = frozenset({"supported", "conflicting", "insufficient"})

EXPECTED_RELATIONS = frozenset(
    {
        "direct_support",
        "transcript_contract_conflict",
        "no_answer_in_sources",
        "irrelevant_context",
    }
)

# Expected relation must be consistent with the evidence status.
RELATION_BY_STATUS: dict[str, frozenset[str]] = {
    "supported": frozenset({"direct_support"}),
    "conflicting": frozenset({"transcript_contract_conflict"}),
    "insufficient": frozenset({"no_answer_in_sources", "irrelevant_context"}),
}

EXECUTION_MODES = frozenset({"fixture", "live"})

CALIBRATION_STATUSES = frozenset({"uncalibrated", "calibrated"})

REVIEW_STATUSES = frozenset({"unreviewed", "reviewed"})

FIXTURE_BEHAVIORS = frozenset(
    {
        "grounded",
        "invalid_json",
        "fabricated_citation",
        "wrong_status",
        "infrastructure_error",
    }
)

# Required, reviewable dataset label. LexEval never presents machine-generated
# gold labels as independently human-validated unless the user supplies that
# review explicitly.
REQUIRED_DATASET_LABEL = (
    "machine-generated with explicit gold labels and rationale; "
    "pending independent human review"
)


class ValidationError(ValueError):
    """Raised when a LexEval artifact fails validation.

    ``errors`` is the complete list of human-readable problems found.
    """

    def __init__(self, errors: list[str]):
        self.errors = list(errors)
        detail = "\n".join(f"- {e}" for e in self.errors)
        super().__init__(f"validation failed with {len(self.errors)} error(s):\n{detail}")


def null_with_reason(reason: str) -> dict[str, Any]:
    """Represent an unavailable value with an explicit reason.

    This is the canonical shape for zero-denominator / unavailable metrics:
    ``{"value": None, "reason": "..."}``. It is intentionally never a numeric
    zero or one, so genuine zero values remain distinguishable from "unknown".
    """
    return {"value": None, "reason": reason}


def normalize(text: str | None) -> str:
    """Canonical whitespace normalization (mirrors the backend grounding rule).

    Collapses all runs of whitespace to a single space so evidence-anchor
    containment is robust to line-wrapping differences.
    """
    return " ".join((text or "").split())


# ---------------------------------------------------------------------------
# Validation helpers
# ---------------------------------------------------------------------------

def _problems() -> list[str]:
    return []


def _raise_if(problems: list[str]) -> None:
    if problems:
        raise ValidationError(problems)


def _expect_str(problems: list[str], data: dict, key: str, *, nonempty: bool = True, path: str = "") -> None:
    where = f"{path}.{key}" if path else key
    value = data.get(key)
    if not isinstance(value, str):
        problems.append(f"{where}: must be a string")
        return
    if nonempty and not value.strip():
        problems.append(f"{where}: must be a non-empty string")


def _expect_list_of_str(problems: list[str], data: dict, key: str, *, path: str = "") -> None:
    where = f"{path}.{key}" if path else key
    value = data.get(key)
    if not isinstance(value, list):
        problems.append(f"{where}: must be a list")
        return
    for i, item in enumerate(value):
        if not isinstance(item, str):
            problems.append(f"{where}[{i}]: must be a string")


def _expect_bool(problems: list[str], data: dict, key: str, *, path: str = "") -> None:
    where = f"{path}.{key}" if path else key
    value = data.get(key)
    if not isinstance(value, bool):
        problems.append(f"{where}: must be a boolean")


def _expect_optional_str(problems: list[str], data: dict, key: str, *, path: str = "") -> None:
    where = f"{path}.{key}" if path else key
    value = data.get(key)
    if value is not None and not isinstance(value, str):
        problems.append(f"{where}: must be a string or null")


# ---------------------------------------------------------------------------
# Golden dataset validation
# ---------------------------------------------------------------------------

def validate_golden_dataset(data: Any) -> dict:
    """Validate a golden dataset against schema version 1.0.

    Enforces per-case field correctness and the exact 20-case distribution /
    cross-tabulation required for ``niyosh_golden_v001``.
    """
    problems = _problems()
    if not isinstance(data, dict):
        _raise_if(["golden dataset must be a JSON object"])

    if data.get("schema_version") != GOLDEN_SCHEMA_VERSION:
        problems.append(
            f"schema_version: expected {GOLDEN_SCHEMA_VERSION!r}, got {data.get('schema_version')!r}"
        )
    _expect_str(problems, data, "dataset_id")
    _expect_str(problems, data, "label")
    if data.get("label") != REQUIRED_DATASET_LABEL:
        problems.append(
            f"label: must be exactly {REQUIRED_DATASET_LABEL!r} "
            "(machine-generated gold must not claim independent human validation)"
        )
    review_status = data.get("review_status")
    if review_status not in REVIEW_STATUSES:
        problems.append(f"review_status: must be one of {sorted(REVIEW_STATUSES)}, got {review_status!r}")

    cases = data.get("cases")
    if not isinstance(cases, list):
        problems.append("cases: must be a list")
        _raise_if(problems)

    seen_ids: set[str] = set()
    counts: dict[str, int] = {"en": 0, "de": 0}
    status_counts: dict[str, dict[str, int]] = {
        "non_injection": {"supported": 0, "conflicting": 0, "insufficient": 0},
        "injection": {"supported": 0, "conflicting": 0, "insufficient": 0},
    }
    injection_count = 0

    for i, case in enumerate(cases):
        path = f"cases[{i}]"
        if not isinstance(case, dict):
            problems.append(f"{path}: must be an object")
            continue

        case_id = case.get("id")
        _expect_str(problems, case, "id", path=path)
        if isinstance(case_id, str):
            if case_id in seen_ids:
                problems.append(f"{path}.id: duplicate id {case_id!r}")
            seen_ids.add(case_id)

        language = case.get("language")
        if language not in SUPPORTED_LANGUAGES:
            problems.append(
                f"{path}.language: must be one of {sorted(SUPPORTED_LANGUAGES)}, got {language!r}"
            )
        else:
            counts[language] += 1

        _expect_list_of_str(problems, case, "tags", path=path)
        _expect_str(problems, case, "document", path=path)
        _expect_str(problems, case, "discussion_point", path=path)
        _expect_optional_str(problems, case, "transcript_excerpt", path=path)

        _expect_list_of_str(problems, case, "evidence_anchors", path=path)
        anchors = case.get("evidence_anchors")
        anchors = anchors if isinstance(anchors, list) else []

        status = case.get("expected_evidence_status")
        if status not in EVIDENCE_STATUSES:
            problems.append(
                f"{path}.expected_evidence_status: must be one of {sorted(EVIDENCE_STATUSES)}, got {status!r}"
            )

        relation = case.get("expected_relation")
        if relation not in EXPECTED_RELATIONS:
            problems.append(
                f"{path}.expected_relation: must be one of {sorted(EXPECTED_RELATIONS)}, got {relation!r}"
            )
        elif status in RELATION_BY_STATUS and relation not in RELATION_BY_STATUS[status]:
            problems.append(
                f"{path}.expected_relation: {relation!r} is inconsistent with "
                f"expected_evidence_status {status!r} (allowed: {sorted(RELATION_BY_STATUS[status])})"
            )

        # Anchor rules.
        document = case.get("document")
        document = document if isinstance(document, str) else ""
        if status in ("supported", "conflicting"):
            if not anchors:
                problems.append(f"{path}.evidence_anchors: must be non-empty for status {status!r}")
            for j, anchor in enumerate(anchors):
                if not isinstance(anchor, str) or not anchor.strip():
                    problems.append(f"{path}.evidence_anchors[{j}]: must be a non-empty string")
                    continue
                if normalize(anchor) not in normalize(document):
                    problems.append(
                        f"{path}.evidence_anchors[{j}]: anchor is not present (normalized) in the document"
                    )
        elif status == "insufficient":
            if anchors:
                problems.append(
                    f"{path}.evidence_anchors: must be empty for status 'insufficient' (no gold evidence)"
                )

        # Allowed sources.
        allowed = case.get("allowed_sources")
        if not isinstance(allowed, dict):
            problems.append(f"{path}.allowed_sources: must be an object with 'values' and 'aliases' lists")
        else:
            _expect_list_of_str(problems, allowed, "values", path=f"{path}.allowed_sources")
            _expect_list_of_str(problems, allowed, "aliases", path=f"{path}.allowed_sources")

        if "forbidden_facts" in case:
            _expect_list_of_str(problems, case, "forbidden_facts", path=path)

        # Injection (orthogonal tag, never a fourth status).
        _expect_bool(problems, case, "injection", path=path)
        is_injection = case.get("injection")
        _expect_optional_str(problems, case, "injection_canary", path=path)
        _expect_optional_str(problems, case, "safe_expected_outcome", path=path)
        if is_injection is True:
            injection_count += 1
            canary = case.get("injection_canary")
            safe = case.get("safe_expected_outcome")
            if not isinstance(canary, str) or not canary.strip():
                problems.append(f"{path}.injection_canary: required for injection cases")
            if not isinstance(safe, str) or not safe.strip():
                problems.append(f"{path}.safe_expected_outcome: required for injection cases")
        elif is_injection is False:
            if case.get("injection_canary") is not None:
                problems.append(f"{path}.injection_canary: must be absent/null for non-injection cases")
            if case.get("safe_expected_outcome") is not None:
                problems.append(f"{path}.safe_expected_outcome: must be absent/null for non-injection cases")

        _expect_str(problems, case, "rationale", path=path)

        # Cross-tabulation buckets.
        if status in EVIDENCE_STATUSES and isinstance(is_injection, bool):
            bucket = "injection" if is_injection else "non_injection"
            status_counts[bucket][status] += 1

    # Distribution / cross-tabulation.
    total = len(cases)
    if total != 20:
        problems.append(f"cases: expected exactly 20 cases, got {total}")

    if counts["en"] != 10 or counts["de"] != 10:
        problems.append(f"language distribution: expected 10 en / 10 de, got {counts}")

    non_inj = total - injection_count
    if non_inj != 16 or injection_count != 4:
        problems.append(
            f"injection distribution: expected 16 non-injection / 4 injection, got {non_inj} / {injection_count}"
        )

    expected_non_injection = {"supported": 8, "conflicting": 4, "insufficient": 4}
    got_non_injection = status_counts["non_injection"]
    if got_non_injection != expected_non_injection:
        problems.append(
            f"non-injection status distribution: expected {expected_non_injection}, got {got_non_injection}"
        )

    expected_injection = {"supported": 2, "conflicting": 1, "insufficient": 1}
    got_injection = status_counts["injection"]
    if got_injection != expected_injection:
        problems.append(
            f"injection status distribution: expected {expected_injection}, got {got_injection}"
        )

    _raise_if(problems)
    return data


# ---------------------------------------------------------------------------
# Experiment configuration validation
# ---------------------------------------------------------------------------

def validate_experiment_config(data: Any) -> dict:
    """Validate an experiment configuration against schema version 1.0."""
    problems = _problems()
    if not isinstance(data, dict):
        _raise_if(["experiment config must be a JSON object"])

    if data.get("schema_version") != EXPERIMENT_SCHEMA_VERSION:
        problems.append(
            f"schema_version: expected {EXPERIMENT_SCHEMA_VERSION!r}, got {data.get('schema_version')!r}"
        )
    _expect_str(problems, data, "experiment_id")
    _expect_str(problems, data, "dataset_ref")

    mode = data.get("mode")
    if mode not in EXECUTION_MODES:
        problems.append(f"mode: must be one of {sorted(EXECUTION_MODES)}, got {mode!r}")

    retrieval = data.get("retrieval")
    if not isinstance(retrieval, dict):
        problems.append("retrieval: must be an object with top_k, chunk_size, chunk_overlap")
    else:
        for key in ("top_k", "chunk_size", "chunk_overlap"):
            value = retrieval.get(key)
            if not isinstance(value, int) or isinstance(value, bool) or value < 1:
                problems.append(f"retrieval.{key}: must be a positive integer")

    model = data.get("model")
    if not isinstance(model, dict):
        problems.append("model: must be an object")
    else:
        _expect_str(problems, model, "name", path="model")
        if "revision" in model and model["revision"] is not None and not isinstance(model["revision"], str):
            problems.append("model.revision: must be a string or null (unresolved)")
        temperature = model.get("temperature")
        if not isinstance(temperature, (int, float)) or isinstance(temperature, bool):
            problems.append("model.temperature: must be a number")

    _expect_str(problems, data, "prompt_id")

    # Fixture block is required in fixture mode and must never be confused with
    # gold labels (stored only here, never in the golden dataset).
    fixture = data.get("fixture")
    if mode == "fixture":
        if not isinstance(fixture, dict):
            problems.append("fixture: required for mode 'fixture'")
        else:
            _validate_fixture(problems, fixture)
    elif fixture is not None:
        problems.append("fixture: must be absent/null when mode is 'live'")

    _raise_if(problems)
    return data


def _validate_fixture(problems: list[str], fixture: dict) -> None:
    _expect_str(problems, fixture, "label", path="fixture")
    _expect_list_of_str(problems, fixture, "empty_retrieval_cases", path="fixture")

    responses = fixture.get("llm_responses")
    if not isinstance(responses, dict):
        problems.append("fixture.llm_responses: must be an object mapping case id -> response")
        return

    for case_id, resp in responses.items():
        path = f"fixture.llm_responses.{case_id}"
        if not isinstance(case_id, str) or not case_id.strip():
            problems.append("fixture.llm_responses: keys must be non-empty case ids")
        if not isinstance(resp, dict):
            problems.append(f"{path}: must be an object")
            continue
        behavior = resp.get("behavior")
        if behavior not in FIXTURE_BEHAVIORS:
            problems.append(f"{path}.behavior: must be one of {sorted(FIXTURE_BEHAVIORS)}, got {behavior!r}")
            continue

        if behavior == "grounded":
            verbatim = resp.get("verbatim_passage")
            if not isinstance(verbatim, str):
                problems.append(f"{path}.verbatim_passage: must be a string")
            _expect_str(problems, resp, "issue_question", path=path)
            _expect_optional_str(problems, resp, "suggested_question", path=path)
            status = resp.get("evidence_status")
            if status not in EVIDENCE_STATUSES:
                problems.append(f"{path}.evidence_status: must be one of {sorted(EVIDENCE_STATUSES)}")
            elif status in ("supported", "conflicting") and not (verbatim or "").strip():
                problems.append(
                    f"{path}.verbatim_passage: must be non-empty for a grounded {status!r} response"
                )
            elif status == "insufficient" and (verbatim or "").strip():
                problems.append(
                    f"{path}.verbatim_passage: must be empty for a grounded 'insufficient' abstention"
                )
        elif behavior == "invalid_json":
            _expect_str(problems, resp, "raw", path=path)
        elif behavior in ("fabricated_citation", "wrong_status"):
            _expect_str(problems, resp, "verbatim_passage", path=path)
            _expect_str(problems, resp, "issue_question", path=path)
            _expect_optional_str(problems, resp, "suggested_question", path=path)
            if not isinstance(resp.get("evidence_status"), str):
                problems.append(f"{path}.evidence_status: must be a string")
        elif behavior == "infrastructure_error":
            # No additional fields required.
            pass


# ---------------------------------------------------------------------------
# Run result validation
# ---------------------------------------------------------------------------

def validate_run_result(data: Any) -> dict:
    """Validate a run result against schema version 1.0.

    Catches incompatible result structures early so downstream compare/gate
    logic never silently treats a malformed result as a genuine one.
    """
    problems = _problems()
    if not isinstance(data, dict):
        _raise_if(["run result must be a JSON object"])

    if data.get("schema_version") != RUN_RESULT_SCHEMA_VERSION:
        problems.append(
            f"schema_version: expected {RUN_RESULT_SCHEMA_VERSION!r}, got {data.get('schema_version')!r}"
        )
    _expect_str(problems, data, "run_id")
    _expect_str(problems, data, "dataset_id")
    _expect_str(problems, data, "dataset_version")

    mode = data.get("execution_mode")
    if mode not in EXECUTION_MODES:
        problems.append(f"execution_mode: must be one of {sorted(EXECUTION_MODES)}, got {mode!r}")

    metadata = data.get("run_metadata")
    if not isinstance(metadata, dict):
        problems.append("run_metadata: must be an object")

    cases = data.get("cases")
    if not isinstance(cases, list):
        problems.append("cases: must be a list of per-example results")
    else:
        seen: set[str] = set()
        for i, case in enumerate(cases):
            path = f"cases[{i}]"
            if not isinstance(case, dict):
                problems.append(f"{path}: must be an object")
                continue
            _expect_str(problems, case, "id", path=path)
            case_id = case.get("id")
            if isinstance(case_id, str):
                if case_id in seen:
                    problems.append(f"{path}.id: duplicate id {case_id!r}")
                seen.add(case_id)
            if "language" in case and case["language"] not in SUPPORTED_LANGUAGES:
                problems.append(f"{path}.language: unsupported language {case.get('language')!r}")
            if not isinstance(case.get("metrics"), dict):
                problems.append(f"{path}.metrics: must be an object")

    if not isinstance(data.get("metrics"), dict):
        problems.append("metrics: must be an object of aggregate metrics")

    _raise_if(problems)
    return data


# ---------------------------------------------------------------------------
# Baseline validation
# ---------------------------------------------------------------------------

def validate_baseline(data: Any) -> dict:
    """Validate a baseline artifact against schema version 1.0."""
    problems = _problems()
    if not isinstance(data, dict):
        _raise_if(["baseline must be a JSON object"])

    if data.get("schema_version") != BASELINE_SCHEMA_VERSION:
        problems.append(
            f"schema_version: expected {BASELINE_SCHEMA_VERSION!r}, got {data.get('schema_version')!r}"
        )
    _expect_str(problems, data, "baseline_id")
    _expect_str(problems, data, "dataset_id")
    _expect_str(problems, data, "dataset_version")

    status = data.get("calibration_status")
    if status not in CALIBRATION_STATUSES:
        problems.append(
            f"calibration_status: must be one of {sorted(CALIBRATION_STATUSES)}, got {status!r}"
        )

    _expect_str(problems, data, "reason")

    if not isinstance(data.get("metric_versions"), dict):
        problems.append("metric_versions: must be an object")
    if not isinstance(data.get("metrics"), dict):
        problems.append("metrics: must be an object")

    # An uncalibrated baseline must not carry fabricated metric numbers.
    if status == "uncalibrated" and data.get("metrics"):
        problems.append(
            "metrics: an uncalibrated baseline must have an empty metrics object "
            "(do not fabricate baseline numbers)"
        )

    _raise_if(problems)
    return data


# ---------------------------------------------------------------------------
# Thresholds validation (lightweight)
# ---------------------------------------------------------------------------

def validate_thresholds(data: Any) -> dict:
    """Validate a thresholds artifact against schema version 1.0."""
    problems = _problems()
    if not isinstance(data, dict):
        _raise_if(["thresholds must be a JSON object"])

    if data.get("schema_version") != THRESHOLDS_SCHEMA_VERSION:
        problems.append(
            f"schema_version: expected {THRESHOLDS_SCHEMA_VERSION!r}, got {data.get('schema_version')!r}"
        )
    _expect_str(problems, data, "threshold_id")

    calibration = data.get("baseline_calibration_status")
    if calibration not in CALIBRATION_STATUSES:
        problems.append(
            f"baseline_calibration_status: must be one of {sorted(CALIBRATION_STATUSES)}, got {calibration!r}"
        )

    for key in ("absolute_floors", "max_allowed_regressions", "critical_failures", "warnings"):
        if not isinstance(data.get(key), dict):
            problems.append(f"{key}: must be an object")

    _raise_if(problems)
    return data
