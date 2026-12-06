"""Generate results.json and summary.md (no dashboard).

Both artifacts are written only to an explicitly supplied evaluation-output
directory outside the product data structure. Fixture output and fixture latency
are clearly distinguished from real model performance; no fake baseline values
or genuine-pass claims are produced.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any


def build_results_json(run_result: dict, comparison: dict | None = None, gates: dict | None = None) -> dict:
    """Return the full JSON payload (run result + optional comparison/gates)."""
    payload = dict(run_result)
    if comparison is not None:
        payload["comparison"] = comparison
    if gates is not None:
        payload["gates"] = gates
    return payload


def _metric_all(agg: Any) -> dict:
    if isinstance(agg, dict):
        return agg.get("all") if isinstance(agg.get("all"), dict) else {}
    return {}


def _fmt_value(value: Any) -> str:
    if value is None:
        return "null"
    if isinstance(value, bool):
        return str(value)
    if isinstance(value, float):
        return f"{value:.4f}"
    return str(value)


def render_summary_md(run_result: dict, comparison: dict | None = None, gates: dict | None = None) -> str:
    """Render a Markdown summary of a run result."""
    md = run_result.get("run_metadata") or {}
    mode = run_result.get("execution_mode") or "fixture"

    lines: list[str] = []
    lines.append("# LexEval Run Summary")
    lines.append("")
    if mode == "fixture":
        lines.append(
            "> **Pipeline/fixture evaluation — not model-quality evaluation.** "
            "Fixture output and fixture latency are not real model performance."
        )
        lines.append("")

    lines.append("## Run metadata")
    lines.append("")
    lines.append(f"- Run ID: `{run_result.get('run_id')}`")
    lines.append(f"- Dataset: `{run_result.get('dataset_id')}` v{run_result.get('dataset_version')}")
    lines.append(f"- Execution mode: `{mode}`")
    if md.get("git_head_sha"):
        lines.append(f"- Git HEAD: `{md.get('git_head_sha')}`")
    lines.append(f"- Working tree dirty: `{md.get('working_tree_dirty')}`")
    lines.append(f"- Timestamp: `{md.get('timestamp')}`")
    lines.append(f"- Python: `{md.get('python_version')}` · OS: `{md.get('os')}`")
    lines.append(f"- Hardware/runner: `{md.get('hardware_runner')}`")
    lines.append(f"- Model: `{md.get('model_name')}` (revision: `{md.get('model_revision')}`)")
    lines.append(f"- Prompt: `{md.get('prompt_id')}` (hash: `{md.get('prompt_hash')}`)")
    lines.append(f"- Embedding model: `{md.get('embedding_model')}` (revision: `{md.get('embedding_revision')}`)")
    lines.append(f"- Chunk size/overlap: `{md.get('chunk_size')}` / `{md.get('chunk_overlap')}` · top-k: `{md.get('top_k')}` · temperature: `{md.get('temperature')}`")
    lines.append(f"- Dataset content hash: `{md.get('dataset_sha256')}`")
    lines.append(f"- Experiment config hash: `{md.get('experiment_sha256')}`")
    lines.append(f"- Fixture config hash: `{md.get('fixture_sha256')}`")
    lines.append(f"- Gold review status: `{md.get('dataset_review_status')}` (not independent human validation)")
    lines.append("")

    # Aggregate metrics
    lines.append("## Aggregate metrics")
    lines.append("")
    lines.append("| metric | version | denominator | coverage | value |")
    lines.append("|---|---|---|---|---|")
    for name, agg in (run_result.get("metrics") or {}).items():
        a = _metric_all(agg)
        denominator = a.get("denominator", a.get("evaluable"))
        lines.append(
            f"| {name} | {a.get('version')} | {_fmt_value(denominator)} | {_fmt_value(a.get('coverage'))} | {_fmt_value(a.get('value'))} |"
        )
    lines.append("")

    # Per-language metrics
    lines.append("## Per-language metrics")
    lines.append("")
    lines.append("| metric | en | de |")
    lines.append("|---|---|---|")
    for name, agg in (run_result.get("metrics") or {}).items():
        a_en = agg.get("en") if isinstance(agg, dict) else None
        a_de = agg.get("de") if isinstance(agg, dict) else None
        en_v = a_en.get("value") if isinstance(a_en, dict) else None
        de_v = a_de.get("value") if isinstance(a_de, dict) else None
        lines.append(f"| {name} | {_fmt_value(en_v)} | {_fmt_value(de_v)} |")
    lines.append("")

    # Failure taxonomy
    taxonomy = (run_result.get("failure_taxonomy") or {}).get("all") or {}
    counts = taxonomy.get("counts") or {}
    lines.append("## Failure taxonomy")
    lines.append("")
    lines.append(f"`{json.dumps(counts, sort_keys=True)}`")
    lines.append("")
    lines.append("- Infrastructure errors: distinct from hallucinations.")
    lines.append("- `pipeline_fallback`: distinct category.")
    lines.append("")

    # Fallback / infra counts
    latency = run_result.get("latency") or {}
    usage = run_result.get("usage") or {}
    cost = run_result.get("cost") or {}
    lines.append("## Latency / usage / cost")
    lines.append("")
    for key in ("retrieval", "generation", "total"):
        s = latency.get(key) or {}
        note = " (fixture latency — not real model latency)" if mode == "fixture" else ""
        lines.append(
            f"- {key}: mean `{_fmt_value(s.get('mean'))}` median `{_fmt_value(s.get('median'))}` p95 `{_fmt_value(s.get('p95'))}` n=`{s.get('count')}`{note}"
        )
    lines.append(f"- Usage coverage: `{_fmt_value(usage.get('value'))}` (invoked `{usage.get('invoked')}`, covered `{usage.get('covered')}`)")
    lines.append(f"- cost_usd: `{cost.get('cost_usd')}` ({cost.get('reason')})")
    lines.append("")

    # Missing metrics
    missing = [name for name, agg in (run_result.get("metrics") or {}).items() if _metric_all(agg).get("value") is None]
    lines.append("## Missing / unavailable metrics")
    lines.append("")
    lines.append(", ".join(missing) if missing else "(none)")
    lines.append("")

    # Per-example results
    lines.append("## Per-example results")
    lines.append("")
    lines.append("| id | lang | source | failure | evidence_status |")
    lines.append("|---|---|---|---|---|")
    for c in run_result.get("cases") or []:
        finding = c.get("finding") or {}
        lines.append(
            f"| {c.get('id')} | {c.get('language')} | {c.get('source')} | {c.get('failure')} | {finding.get('evidence_status')} |"
        )
    lines.append("")

    # Comparison
    if comparison is not None:
        lines.append("## Comparison")
        lines.append("")
        if not comparison.get("compatible"):
            lines.append(f"- Incompatible: {comparison.get('incompatibility_reasons')}")
        elif not comparison.get("claims_allowed"):
            lines.append(f"- {comparison.get('note', 'No improvement/regression claims (baseline not calibrated).')}")
        else:
            if comparison.get("experimental_factors"):
                lines.append("- Experimental factors: " + "; ".join(comparison["experimental_factors"]))
            for name, m in (comparison.get("per_metric") or {}).items():
                lines.append(
                    f"- {name}: improved={len(m.get('improved') or [])} regressed={len(m.get('regressed') or [])} "
                    f"unchanged={len(m.get('unchanged') or [])} missing={len(m.get('missing') or [])} "
                    f"unevaluable={len(m.get('unevaluable') or [])} delta={_fmt_value(m.get('aggregate_delta'))}"
                )
        lines.append("")

    # Gates
    if gates is not None:
        lines.append("## Quality gates (report-only)")
        lines.append("")
        lines.append(f"- Report-only: `{gates.get('report_only')}`")
        lines.append(f"- Baseline calibration: `{gates.get('baseline_calibration_status')}`")
        lines.append(f"- Genuine pass: `{gates.get('genuine_pass')}`")
        lines.append(f"- Critical failures: `{gates.get('critical_failures')}`")
        lines.append(f"- Warnings: `{[w.get('id') for w in (gates.get('warnings') or [])]}`")
        lines.append(f"- Missing metrics: `{gates.get('missing_metrics')}`")
        lines.append(f"- Gold independent validation: `{gates.get('gold_independent_validation')}`")
        lines.append("")

    return "\n".join(lines)


def write_report(
    run_result: dict,
    output_dir: str | Path,
    comparison: dict | None = None,
    gates: dict | None = None,
) -> dict:
    """Write ``results.json`` and ``summary.md`` into ``output_dir``.

    Returns a dict with the two written paths. ``output_dir`` must be outside the
    product data structure.
    """
    out = Path(output_dir)
    out.mkdir(parents=True, exist_ok=True)

    results_path = out / "results.json"
    summary_path = out / "summary.md"

    results_path.write_text(
        json.dumps(build_results_json(run_result, comparison, gates), indent=2, ensure_ascii=False),
        encoding="utf-8",
    )
    summary_path.write_text(render_summary_md(run_result, comparison, gates), encoding="utf-8")

    return {"results_json": str(results_path), "summary_md": str(summary_path)}
