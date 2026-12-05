"""Render the offline quality report."""

from agents.report import BatchReport
from domain.jobs import JobStatus
from domain.models import Severity


def summary(r: BatchReport) -> str:
    return (
        f"Success: {r.status_counts[JobStatus.VALIDATED]}/{r.total_models} validated "
        f"({r.success_rate:.1%}). WARNING values: {r.flagged_values(Severity.WARNING)}; "
        f"ERROR values: {r.flagged_values(Severity.ERROR)}. Total tokens: {r.total_tokens}"
    )


def markdown(r: BatchReport) -> str:
    lines = ["# Batch quality report", "", summary(r), "", "## Jobs by status", ""]
    lines.extend(f"- {s.value}: {n}" for s, n in r.status_counts.items())
    for title, entries in [("FAILED", r.failed_downloads), ("NOT_FOUND", r.not_found)]:
        lines.extend(["", f"## {title} models", ""])
        lines.extend([f"- {entry}" for entry in entries] or ["None."])
    lines.extend(["", "## Field coverage (non-NA / all models)", ""])
    lines.extend(
        [
            f"- {f}: {n}/{r.total_models} ({r.field_coverage[f]:.1%})"
            for f, n in sorted(r.covered_models.items())
        ]
        or ["No fields recorded."]
    )
    lines.extend(["", "## Validation issues", ""])
    lines.extend(
        [
            f"- {i.severity.value} — {i.model_id} ({i.field or 'model-level'}): {i.reason}"
            for i in r.to_check
        ]
        or ["No issues recorded."]
    )
    lines.extend(["", "## Recorded step latency (seconds)", ""])
    for step, seconds in sorted(r.agent_latency_s.items()):
        n = r.latency_samples[step]
        lines.append(f"- {step}: average {seconds / n:.3f}, total {seconds:.3f} ({n} samples)")
    if not r.agent_latency_s:
        lines.append("No timings recorded.")
    return "\n".join(lines) + "\n"
