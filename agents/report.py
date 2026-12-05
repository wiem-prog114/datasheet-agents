"""Summarize one snapshot of the job store without running any pipeline steps."""

from collections import Counter, defaultdict

from domain.jobs import JobStatus
from domain.models import NA, JobState, QualityReport, Severity, ValidationIssue


class BatchReport(QualityReport):
    covered_models: dict[str, int]
    latency_samples: dict[str, int]
    ranking_tokens: int  # Search stores a combined count, not input/output counts.

    @property
    def total_tokens(self) -> int:
        return self.ranking_tokens + self.tokens_in + self.tokens_out

    def flagged_values(self, severity: Severity) -> int:
        return len(
            {
                (i.model_id, i.field)
                for i in self.to_check
                if i.severity == severity and i.field is not None
            }
        )


class ReportAgent:
    def run(self, jobs: list[JobState]) -> BatchReport:
        counts = Counter(job.status for job in jobs)
        covered: Counter[str] = Counter()
        timings: dict[str, list[float]] = defaultdict(list)
        issues = []
        failed = []
        missing = []
        ranking = tokens_in = tokens_out = 0
        for job in jobs:
            data = job.data
            reason = f"{job.model_id}: {job.last_error or 'No reason recorded'}"
            if job.status == JobStatus.FAILED:
                failed.append(reason)
            elif job.status == JobStatus.NOT_FOUND:
                missing.append(reason)

            validation = data.get("validation", {})
            extraction = data.get("extraction", validation.get("result", {}))
            final = validation.get("result", extraction)
            for field, entry in final.get("values", {}).items():
                covered[field] += entry.get("value") not in (NA, None)
            issues.extend(ValidationIssue.model_validate(i) for i in validation.get("issues", []))

            ranking += data.get("search_llm_tokens", 0)
            tokens_in += extraction.get("tokens_in", 0)
            tokens_out += extraction.get("tokens_out", 0)
            samples = {
                k.removesuffix("_latency_s"): v
                for k, v in data.items()
                if k.endswith("_latency_s") and v is not None
            }
            if "latency_s" in extraction:
                samples.setdefault("extraction", extraction["latency_s"])
            for step, seconds in samples.items():
                timings[step].append(seconds)

        return BatchReport(
            total_models=len(jobs),
            status_counts={s: counts[s] for s in JobStatus},
            failed_downloads=failed,
            not_found=missing,
            to_check=issues,
            covered_models=dict(covered),
            field_coverage={f: n / len(jobs) for f, n in covered.items()},
            tokens_in=tokens_in,
            tokens_out=tokens_out,
            ranking_tokens=ranking,
            agent_latency_s={s: sum(v) for s, v in timings.items()},
            latency_samples={s: len(v) for s, v in timings.items()},
        )
