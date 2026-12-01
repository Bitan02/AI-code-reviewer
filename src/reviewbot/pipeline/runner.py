"""The review pipeline as an explicit sequence of stages.

    plan -> guard -> understand -> specialists -> aggregate        (post: github/review_pr.py)

Each stage is a function that takes the RunState and returns it with its part filled in.
There is no framework: reading this file top to bottom *is* the control flow.

Failure policy (the core reliability promise):
- A failed piece of work is recorded in `state.failures` and the pipeline keeps going.
- `understand` failing is not fatal: specialists review without the summary.
- A failed specialist pass on one unit doesn't stop the other passes.
- Limits (max units, run deadline, budget) never cut work silently: whatever wasn't reviewed
  is listed as a failure with the reason.
- The result says `complete: false` and lists exactly what was not reviewed.
"""

from __future__ import annotations

import asyncio
import time
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any, Literal

from reviewbot import log
from reviewbot.config import ReviewConfig
from reviewbot.diff.chunk import SourceProvider, plan_review
from reviewbot.diff.parse import parse_diff
from reviewbot.diff.render import estimate_tokens, render_unit
from reviewbot.llm.budget import BudgetTracker
from reviewbot.llm.client import LLMClient
from reviewbot.llm.pacing import NoPacer, Pacer
from reviewbot.llm.structured import CallPolicy, StructuredResult, call_structured
from reviewbot.models import (
    Category,
    Coverage,
    DroppedFinding,
    Failure,
    Finding,
    IntentSummary,
    ReviewPlan,
    ReviewResult,
    ReviewUnit,
    SingleResponse,
    SpecialistResponse,
    StageReport,
    Usage,
)
from reviewbot.pipeline.aggregate import aggregate
from reviewbot.pipeline.injection import detect_injection
from reviewbot.pipeline.sanitize import sanitize_finding
from reviewbot.prompts import new_nonce
from reviewbot.prompts import single as single_prompts
from reviewbot.prompts import specialists as specialist_prompts
from reviewbot.prompts import understand as understand_prompts
from reviewbot.retry import RetryPolicy

CATEGORIES: tuple[Category, ...] = tuple(Category)


@dataclass
class RunState:
    diff_text: str
    pr_title: str
    pr_body: str
    config: ReviewConfig
    run_id: str = field(default_factory=lambda: uuid.uuid4().hex[:12])
    nonce: str = field(default_factory=new_nonce)
    started: float = field(default_factory=time.monotonic)
    pacing_wait_at_start: float = 0.0  # the pacer can be shared across runs
    plan: ReviewPlan | None = None
    units_to_review: list[ReviewUnit] = field(default_factory=list)
    intent: IntentSummary | None = None
    intent_partial: bool = False
    injection_suspected: bool = False
    raw_findings: list[Finding] = field(default_factory=list)
    findings: list[Finding] = field(default_factory=list)
    dropped: list[DroppedFinding] = field(default_factory=list)
    failures: list[Failure] = field(default_factory=list)
    passes_ok: int = 0
    llm_attempts: int = 0
    llm_reasks: int = 0
    served_models: set[str] = field(default_factory=set)
    stages: list[StageReport] = field(default_factory=list)

    def time_left(self) -> float:
        return self.config.run_deadline_s - (time.monotonic() - self.started)


@dataclass
class Deps:
    client: LLMClient
    budget: BudgetTracker
    source: SourceProvider | None = None
    usd_inr: float = 89.0
    pacer: Pacer = field(default_factory=NoPacer)
    retry: RetryPolicy | None = None  # None -> built from config


StageFn = Callable[[RunState, Deps], Awaitable[RunState]]


def _short_error(e: BaseException) -> str:
    return f"{type(e).__name__}: {e}"[:500]


def _policy(state: RunState, deps: Deps) -> CallPolicy:
    cfg = state.config
    return CallPolicy(
        retry=deps.retry or RetryPolicy(max_attempts=cfg.max_attempts),
        max_reasks=cfg.max_reasks,
        call_timeout_s=cfg.call_timeout_s,
    )


def _track(state: RunState, r: StructuredResult[Any]) -> None:
    state.llm_attempts += r.attempts
    state.llm_reasks += r.reasks
    state.served_models.add(r.served_model)


# ---------------------------------------------------------------- stages


async def plan_stage(state: RunState, deps: Deps) -> RunState:
    files = parse_diff(state.diff_text)
    state.plan = plan_review(
        files,
        unit_token_budget=state.config.unit_token_budget,
        source=deps.source,
        context_lines=state.config.context_lines,
    )
    log.log("plan", run_id=state.run_id, files=len(files), units=len(state.plan.units),
            skipped=[s.path for s in state.plan.skipped],
            unit_tokens=[u.est_tokens for u in state.plan.units])
    return state


async def guard_stage(state: RunState, deps: Deps) -> RunState:
    """No LLM here: limits and the deterministic injection scan."""
    assert state.plan is not None
    units = state.plan.units
    limit = state.config.max_units
    state.units_to_review = units[:limit]
    for u in units[limit:]:  # never silently: every unit over the limit is listed
        state.failures.append(Failure(
            stage="guard", unit_id=u.id, files=u.files,
            error=f"not reviewed: diff has {len(units)} units, limit is {limit}"))
    if len(units) > limit:
        log.log("guard_limit", run_id=state.run_id, units=len(units), limit=limit)

    rule_findings, pr_text_suspicious = detect_injection(
        state.plan.files, pr_title=state.pr_title, pr_body=state.pr_body)
    state.raw_findings.extend(rule_findings)
    state.injection_suspected = bool(rule_findings) or pr_text_suspicious
    if state.injection_suspected:
        log.log("injection_suspected", run_id=state.run_id,
                lines=[(f.file, f.line) for f in rule_findings],
                pr_text=pr_text_suspicious)
    return state


async def understand_stage(state: RunState, deps: Deps) -> RunState:
    assert state.plan is not None
    if not state.units_to_review or state.config.mode == "single":
        return state  # the single-prompt baseline has no separate understand step
    overview = "\n".join(
        f"- {f.path} ({f.status}, +{sum(ln.kind == 'add' for h in f.hunks for ln in h.lines)}"
        f"/-{sum(ln.kind == 'del' for h in f.hunks for ln in h.lines)})"
        for f in state.plan.files
    )
    # The summary only needs the gist. If the whole diff doesn't fit, we use the first units
    # and say so (in the prompt AND in the result). Specialists still see every unit.
    parts: list[str] = []
    used = 0
    for unit in state.units_to_review:
        text = render_unit(unit)
        t = estimate_tokens(text)
        if parts and used + t > state.config.understand_token_budget:
            state.intent_partial = True
            break
        parts.append(text)
        used += t
    user = understand_prompts.build_user(
        title=state.pr_title, body=state.pr_body, file_overview=overview,
        diff_text="\n\n".join(parts), partial=state.intent_partial, nonce=state.nonce,
    )
    try:
        r = await asyncio.wait_for(
            call_structured(
                deps.client, deps.budget, IntentSummary,
                system=understand_prompts.SYSTEM, user=user,
                max_output_tokens=state.config.understand_max_output_tokens,
                pacer=deps.pacer, policy=_policy(state, deps),
                log_ctx={"run_id": state.run_id, "stage": "understand"},
            ),
            timeout=max(1.0, state.time_left()),
        )
        state.intent = r.value
        _track(state, r)
    except Exception as e:  # noqa: BLE001 - any failure here is recorded, not fatal
        state.failures.append(Failure(stage="understand", error=_short_error(e)))
        log.log("stage_error", run_id=state.run_id, stage="understand",
                error=_short_error(e))
    return state


async def _one_pass(state: RunState, deps: Deps, unit: ReviewUnit, category: Category,
                    sem: asyncio.Semaphore) -> None:
    def fail(error: str) -> None:
        state.failures.append(Failure(stage="specialists", unit_id=unit.id,
                                      category=category, files=unit.files, error=error))
        log.log("pass_error", run_id=state.run_id, unit=unit.id,
                category=category.value, error=error)

    async with sem:
        if state.time_left() <= 0:
            fail("not reviewed: run deadline reached before this pass started")
            return
        t0 = time.perf_counter()
        try:
            r = await asyncio.wait_for(
                call_structured(
                    deps.client, deps.budget, SpecialistResponse,
                    system=specialist_prompts.build_system(category),
                    user=specialist_prompts.build_user(
                        intent=state.intent, unit_text=render_unit(unit), nonce=state.nonce),
                    max_output_tokens=state.config.specialist_max_output_tokens,
                    pacer=deps.pacer, policy=_policy(state, deps),
                    log_ctx={"run_id": state.run_id, "unit": unit.id,
                             "category": category.value},
                ),
                timeout=max(1.0, state.time_left()),
            )
        except TimeoutError:
            fail("not reviewed: run deadline reached during this pass")
            return
        except Exception as e:  # noqa: BLE001
            fail(_short_error(e))
            return
        state.passes_ok += 1
        _track(state, r)
        for i, d in enumerate(r.value.findings):
            state.raw_findings.append(Finding(
                **d.model_dump(), id=f"{unit.id}-{category.value}-{i}",
                category=category, unit_id=unit.id))
        log.log("pass_done", run_id=state.run_id, unit=unit.id, category=category.value,
                findings=len(r.value.findings), attempts=r.attempts, reasks=r.reasks,
                input_tokens=r.usage.input_tokens, output_tokens=r.usage.output_tokens,
                cost_usd=round(r.usage.cost_usd, 6),
                ms=int((time.perf_counter() - t0) * 1000))


async def _single_pass(state: RunState, deps: Deps, unit: ReviewUnit,
                       sem: asyncio.Semaphore) -> None:
    """Ablation baseline: one prompt reviews the unit for every category at once."""
    async with sem:
        if state.time_left() <= 0:
            state.failures.append(Failure(stage="specialists", unit_id=unit.id,
                                          files=unit.files,
                                          error="not reviewed: run deadline reached"))
            return
        try:
            r = await asyncio.wait_for(
                call_structured(
                    deps.client, deps.budget, SingleResponse,
                    system=single_prompts.SYSTEM,
                    user=single_prompts.build_user(unit_text=render_unit(unit),
                                                   nonce=state.nonce),
                    max_output_tokens=state.config.specialist_max_output_tokens,
                    pacer=deps.pacer, policy=_policy(state, deps),
                    log_ctx={"run_id": state.run_id, "unit": unit.id, "category": "all"},
                ),
                timeout=max(1.0, state.time_left()),
            )
        except Exception as e:  # noqa: BLE001
            msg = ("not reviewed: run deadline reached during this pass"
                   if isinstance(e, TimeoutError) else _short_error(e))
            state.failures.append(Failure(stage="specialists", unit_id=unit.id,
                                          files=unit.files, error=msg))
            log.log("pass_error", run_id=state.run_id, unit=unit.id, category="all",
                    error=msg)
            return
        state.passes_ok += 1
        _track(state, r)
        for i, d in enumerate(r.value.findings):
            state.raw_findings.append(Finding(**d.model_dump(), id=f"{unit.id}-single-{i}",
                                              unit_id=unit.id))
        log.log("pass_done", run_id=state.run_id, unit=unit.id, category="all",
                findings=len(r.value.findings), attempts=r.attempts, reasks=r.reasks,
                input_tokens=r.usage.input_tokens, output_tokens=r.usage.output_tokens,
                cost_usd=round(r.usage.cost_usd, 6))


def passes_per_unit(config: ReviewConfig) -> int:
    return 1 if config.mode == "single" else len(CATEGORIES)


async def specialists_stage(state: RunState, deps: Deps) -> RunState:
    sem = asyncio.Semaphore(state.config.max_concurrency)
    if state.config.mode == "single":
        await asyncio.gather(*(_single_pass(state, deps, u, sem)
                               for u in state.units_to_review))
        return state
    await asyncio.gather(*(
        _one_pass(state, deps, unit, cat, sem)
        for unit in state.units_to_review for cat in CATEGORIES
    ))
    return state


async def aggregate_stage(state: RunState, deps: Deps) -> RunState:
    assert state.plan is not None
    commentable = {f.path: f.commentable_lines() for f in state.plan.files
                   if f.new_path is not None}
    kept, state.dropped = aggregate(
        state.raw_findings, commentable,
        threshold=state.config.confidence_threshold,
        max_comments=state.config.max_comments,
    )
    state.findings = [sanitize_finding(f) for f in kept]
    reasons: dict[str, int] = {}
    for d in state.dropped:
        reasons[d.reason] = reasons.get(d.reason, 0) + 1
    log.log("aggregate", run_id=state.run_id, raw=len(state.raw_findings),
            kept=len(state.findings), dropped=reasons)
    return state


PIPELINE: list[tuple[str, StageFn]] = [
    ("plan", plan_stage),
    ("guard", guard_stage),
    ("understand", understand_stage),
    ("specialists", specialists_stage),
    ("aggregate", aggregate_stage),
]


# ---------------------------------------------------------------- runner


def _stage_status(name: str, state: RunState) -> Literal["ok", "partial", "failed"]:
    mine = [f for f in state.failures if f.stage == name]
    if not mine:
        return "ok"
    if name in ("specialists", "guard") and state.passes_ok > 0:
        return "partial"
    return "failed"


async def run_review(
    diff_text: str,
    deps: Deps,
    *,
    config: ReviewConfig | None = None,
    pr_title: str = "",
    pr_body: str = "",
) -> ReviewResult:
    state = RunState(diff_text=diff_text, pr_title=pr_title, pr_body=pr_body,
                     config=config or ReviewConfig(),
                     pacing_wait_at_start=deps.pacer.total_wait_s)
    log.log("run_start", run_id=state.run_id, model=f"{deps.client.provider}:"
            f"{deps.client.model}", cap_usd=round(deps.budget.cap_usd, 4))

    for name, stage in PIPELINE:
        before = deps.budget.usage.model_copy()
        t0 = time.perf_counter()
        state = await stage(state, deps)
        after = deps.budget.usage
        stage_usage = Usage(
            calls=after.calls - before.calls,
            input_tokens=after.input_tokens - before.input_tokens,
            output_tokens=after.output_tokens - before.output_tokens,
            cost_usd=after.cost_usd - before.cost_usd,
        )
        report = StageReport(name=name, status=_stage_status(name, state),
                             duration_ms=int((time.perf_counter() - t0) * 1000),
                             usage=stage_usage)
        state.stages.append(report)
        log.log("stage_done", run_id=state.run_id, stage=name, status=report.status,
                ms=report.duration_ms, calls=stage_usage.calls,
                input_tokens=stage_usage.input_tokens,
                output_tokens=stage_usage.output_tokens,
                cost_usd=round(stage_usage.cost_usd, 6))

    return _build_result(state, deps)


def _build_result(state: RunState, deps: Deps) -> ReviewResult:
    assert state.plan is not None
    if any("BudgetExceeded" in f.error for f in state.failures):
        log.log("budget_warning", run_id=state.run_id,
                message="run budget reached; some passes were not run")
    usage = deps.budget.usage
    return ReviewResult(
        run_id=state.run_id,
        model=f"{deps.client.provider}:{deps.client.model}",
        served_models=sorted(state.served_models),
        intent=state.intent,
        findings=state.findings,
        dropped=state.dropped,
        raw_findings=state.raw_findings,
        coverage=Coverage(
            complete=not state.failures,
            units_total=len(state.plan.units),
            passes_total=len(state.plan.units) * passes_per_unit(state.config),
            passes_ok=state.passes_ok,
            skipped_files=state.plan.skipped,
            failures=state.failures,
            intent_from_partial_diff=state.intent_partial,
            injection_suspected=state.injection_suspected,
        ),
        stages=state.stages,
        usage=usage,
        cost_inr=round(usage.cost_usd * deps.usd_inr, 4),
        duration_ms=int((time.monotonic() - state.started) * 1000),
        llm_attempts=state.llm_attempts,
        llm_reasks=state.llm_reasks,
        # This run's own waiting only: a shared pacer's total covers earlier runs too.
        pacing_wait_s=round(deps.pacer.total_wait_s - state.pacing_wait_at_start, 2),
        settings=dict(state.config.model_dump()),
    )


__all__ = ["CATEGORIES", "Deps", "RunState", "run_review"]
