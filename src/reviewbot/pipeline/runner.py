"""The review pipeline as an explicit sequence of stages.

    plan -> understand -> specialists -> aggregate        (post comes in phase 6)

Each stage is a function that takes the RunState and returns it with its part filled in.
There is no framework: reading this file top to bottom *is* the control flow.

Failure policy (the core reliability promise):
- A failed piece of work is recorded in `state.failures` and the pipeline keeps going.
- `understand` failing is not fatal: specialists review without the summary.
- A failed specialist pass on one unit doesn't stop the other passes.
- The result says `complete: false` and lists exactly what was not reviewed.
"""

from __future__ import annotations

import asyncio
import time
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field

from reviewbot import log
from reviewbot.config import ReviewConfig
from reviewbot.diff.chunk import SourceProvider, plan_review
from reviewbot.diff.parse import parse_diff
from reviewbot.diff.render import estimate_tokens, render_unit
from reviewbot.llm.budget import BudgetExceededError, BudgetTracker
from reviewbot.llm.client import LLMClient
from reviewbot.llm.structured import call_structured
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
    SpecialistResponse,
    StageReport,
    Usage,
)
from reviewbot.pipeline.aggregate import aggregate
from reviewbot.prompts import new_nonce
from reviewbot.prompts import specialists as specialist_prompts
from reviewbot.prompts import understand as understand_prompts

CATEGORIES: tuple[Category, ...] = tuple(Category)


@dataclass
class RunState:
    diff_text: str
    pr_title: str
    pr_body: str
    config: ReviewConfig
    run_id: str = field(default_factory=lambda: uuid.uuid4().hex[:12])
    nonce: str = field(default_factory=new_nonce)
    plan: ReviewPlan | None = None
    intent: IntentSummary | None = None
    intent_partial: bool = False
    raw_findings: list[Finding] = field(default_factory=list)
    findings: list[Finding] = field(default_factory=list)
    dropped: list[DroppedFinding] = field(default_factory=list)
    failures: list[Failure] = field(default_factory=list)
    passes_ok: int = 0
    served_models: set[str] = field(default_factory=set)
    stages: list[StageReport] = field(default_factory=list)


@dataclass
class Deps:
    client: LLMClient
    budget: BudgetTracker
    source: SourceProvider | None = None
    usd_inr: float = 89.0


StageFn = Callable[[RunState, Deps], Awaitable[RunState]]


def _short_error(e: BaseException) -> str:
    return f"{type(e).__name__}: {e}"[:500]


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


async def understand_stage(state: RunState, deps: Deps) -> RunState:
    assert state.plan is not None
    if not state.plan.units:
        return state
    overview = "\n".join(
        f"- {f.path} ({f.status}, +{sum(ln.kind == 'add' for h in f.hunks for ln in h.lines)}"
        f"/-{sum(ln.kind == 'del' for h in f.hunks for ln in h.lines)})"
        for f in state.plan.files
    )
    # The summary only needs the gist. If the whole diff doesn't fit, we use the first units
    # and say so (in the prompt AND in the result). Specialists still see every unit.
    parts: list[str] = []
    used = 0
    for unit in state.plan.units:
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
        intent, _, served = await call_structured(
            deps.client, deps.budget, IntentSummary,
            system=understand_prompts.SYSTEM, user=user,
            max_output_tokens=state.config.understand_max_output_tokens,
        )
        state.intent = intent
        state.served_models.add(served)
    except Exception as e:  # noqa: BLE001 - any failure here is recorded, not fatal
        state.failures.append(Failure(stage="understand", error=_short_error(e)))
        log.log("stage_error", run_id=state.run_id, stage="understand",
                error=_short_error(e))
    return state


async def _one_pass(state: RunState, deps: Deps, unit: ReviewUnit, category: Category,
                    sem: asyncio.Semaphore) -> None:
    async with sem:
        t0 = time.perf_counter()
        try:
            resp, usage, served = await call_structured(
                deps.client, deps.budget, SpecialistResponse,
                system=specialist_prompts.build_system(category),
                user=specialist_prompts.build_user(
                    intent=state.intent, unit_text=render_unit(unit), nonce=state.nonce),
                max_output_tokens=state.config.specialist_max_output_tokens,
            )
        except Exception as e:  # noqa: BLE001
            state.failures.append(Failure(stage="specialists", unit_id=unit.id,
                                          category=category, files=unit.files,
                                          error=_short_error(e)))
            log.log("pass_error", run_id=state.run_id, unit=unit.id,
                    category=category.value, error=_short_error(e))
            return
        state.passes_ok += 1
        state.served_models.add(served)
        for i, d in enumerate(resp.findings):
            state.raw_findings.append(Finding(
                **d.model_dump(), id=f"{unit.id}-{category.value}-{i}",
                category=category, unit_id=unit.id))
        log.log("pass_done", run_id=state.run_id, unit=unit.id, category=category.value,
                findings=len(resp.findings), input_tokens=usage.input_tokens,
                output_tokens=usage.output_tokens, cost_usd=round(usage.cost_usd, 6),
                ms=int((time.perf_counter() - t0) * 1000))


async def specialists_stage(state: RunState, deps: Deps) -> RunState:
    assert state.plan is not None
    sem = asyncio.Semaphore(state.config.max_concurrency)
    await asyncio.gather(*(
        _one_pass(state, deps, unit, cat, sem)
        for unit in state.plan.units for cat in CATEGORIES
    ))
    return state


async def aggregate_stage(state: RunState, deps: Deps) -> RunState:
    assert state.plan is not None
    commentable = {f.path: f.commentable_lines() for f in state.plan.files
                   if f.new_path is not None}
    state.findings, state.dropped = aggregate(
        state.raw_findings, commentable,
        threshold=state.config.confidence_threshold,
        max_comments=state.config.max_comments,
    )
    reasons: dict[str, int] = {}
    for d in state.dropped:
        reasons[d.reason] = reasons.get(d.reason, 0) + 1
    log.log("aggregate", run_id=state.run_id, raw=len(state.raw_findings),
            kept=len(state.findings), dropped=reasons)
    return state


PIPELINE: list[tuple[str, StageFn]] = [
    ("plan", plan_stage),
    ("understand", understand_stage),
    ("specialists", specialists_stage),
    ("aggregate", aggregate_stage),
]


# ---------------------------------------------------------------- runner


def _stage_status(name: str, state: RunState) -> str:
    mine = [f for f in state.failures if f.stage == name]
    if not mine:
        return "ok"
    if name == "specialists" and state.passes_ok > 0:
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
                     config=config or ReviewConfig())
    t_run = time.perf_counter()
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

    return _build_result(state, deps, int((time.perf_counter() - t_run) * 1000))


def _build_result(state: RunState, deps: Deps, duration_ms: int) -> ReviewResult:
    assert state.plan is not None
    passes_total = len(state.plan.units) * len(CATEGORIES)
    budget_hit = any("BudgetExceeded" in f.error for f in state.failures)
    coverage = Coverage(
        complete=not state.failures,
        units_total=len(state.plan.units),
        passes_total=passes_total,
        passes_ok=state.passes_ok,
        skipped_files=state.plan.skipped,
        failures=state.failures,
        intent_from_partial_diff=state.intent_partial,
    )
    if budget_hit:
        log.log("budget_warning", run_id=state.run_id,
                message="run budget reached; some passes were not run")
    usage = deps.budget.usage
    cfg = state.config
    return ReviewResult(
        run_id=state.run_id,
        model=f"{deps.client.provider}:{deps.client.model}",
        served_models=sorted(state.served_models),
        intent=state.intent,
        findings=state.findings,
        dropped=state.dropped,
        coverage=coverage,
        stages=state.stages,
        usage=usage,
        cost_inr=round(usage.cost_usd * deps.usd_inr, 4),
        duration_ms=duration_ms,
        settings={k: v for k, v in cfg.model_dump().items()},
    )


__all__ = ["BudgetExceededError", "Deps", "RunState", "run_review"]
