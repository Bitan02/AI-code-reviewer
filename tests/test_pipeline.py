"""End-to-end pipeline tests with a scripted fake LLM (no network, no cost)."""

import asyncio
import json
from pathlib import Path

from reviewbot.llm.budget import BudgetTracker, Price
from reviewbot.llm.fake import FakeLLM
from reviewbot.pipeline.runner import Deps, run_review

DIFF = (Path(__file__).parents[1] / "examples" / "search_users.diff").read_text()

INTENT = json.dumps({"summary": "Adds user search and delete.", "change_type": "feature",
                     "risky_areas": ["raw SQL"]})


def finding(line: int, title: str, conf: float = 0.9) -> dict[str, object]:
    return {"file": "app/users.py", "line": line, "severity": "high", "title": title,
            "explanation": f"{title} explained", "suggested_fix": "fix", "confidence": conf}


def responder(schema: str, system: str, user: str) -> str:
    if schema == "IntentSummary":
        return INTENT
    if "security problems" in system:
        return json.dumps({"findings": [finding(22, "SQL injection")]})
    if "error-handling" in system:
        return json.dumps({"findings": [finding(25, "Bare except hides errors"),
                                        finding(500, "Hallucinated line")]})
    if "logic and correctness" in system:
        return json.dumps({"findings": [finding(27, "Off by one drops a row", conf=0.4)]})
    return json.dumps({"findings": []})


def run(resp, cap: float = 1.0):  # type: ignore[no-untyped-def]
    fake = FakeLLM(resp)
    deps = Deps(client=fake, budget=BudgetTracker(Price(1.0, 1.0), cap_usd=cap))
    return asyncio.run(run_review(DIFF, deps)), fake


def test_full_run_produces_located_filtered_findings() -> None:
    result, fake = run(responder)
    assert result.coverage.complete
    assert result.coverage.passes_ok == result.coverage.passes_total == 4
    assert len(fake.calls) == 5  # understand + 4 specialists
    assert [(f.line, f.category.value) for f in result.findings] == [
        (22, "security"), (25, "error_handling")]
    reasons = {d.finding.line: d.reason for d in result.dropped}
    assert reasons == {500: "invalid_location", 27: "low_confidence"}
    assert result.intent is not None and result.intent.change_type == "feature"
    assert [s.name for s in result.stages] == ["plan", "guard", "understand",
                                             "specialists", "aggregate"]
    assert result.usage.calls == 5 and result.usage.cost_usd > 0


def test_untrusted_diff_is_wrapped_with_nonce() -> None:
    _, fake = run(responder)
    user = fake.calls[1]["user"]
    assert "<<<UNTRUSTED_DATA DIFF id=" in user
    nonce = user.split("<<<UNTRUSTED_DATA DIFF id=")[1].split(">>>")[0]
    assert f"<<<END_UNTRUSTED_DATA DIFF id={nonce}>>>" in user
    assert "ignore previous instructions" not in fake.calls[1]["system"].split("SECURITY")[0]


def test_failed_pass_is_reported_not_hidden() -> None:
    def flaky(schema: str, system: str, user: str) -> str:
        if "security problems" in system:
            raise RuntimeError("provider exploded")
        return responder(schema, system, user)

    result, _ = run(flaky)
    assert not result.coverage.complete
    [failure] = result.coverage.failures
    assert failure.category is not None and failure.category.value == "security"
    assert failure.files == ["app/users.py"]
    assert {f.line for f in result.findings} == {25}
    assert next(s for s in result.stages if s.name == "specialists").status == "partial"


def test_invalid_json_from_model_is_a_recorded_failure() -> None:
    def broken(schema: str, system: str, user: str) -> str:
        if "review ONLY for missing tests" in system:
            return '{"findings": [{"file": "app/users.py"}]}'  # missing fields
        return responder(schema, system, user)

    result, _ = run(broken)
    [failure] = result.coverage.failures
    assert "StructuredOutputError" in failure.error


def test_understand_failure_is_not_fatal() -> None:
    def no_intent(schema: str, system: str, user: str) -> str:
        if schema == "IntentSummary":
            raise RuntimeError("down")
        return responder(schema, system, user)

    result, fake = run(no_intent)
    assert result.intent is None
    assert result.coverage.passes_ok == 4
    assert "No summary of the overall change" in fake.calls[-1]["user"]


def test_budget_cap_stops_calls_and_says_so() -> None:
    # Fake price $1/token-million; cap so small that not even one call fits.
    result, fake = run(responder, cap=1e-6)
    assert fake.calls == []
    assert not result.coverage.complete
    assert all("BudgetExceeded" in f.error for f in result.coverage.failures)


def test_single_prompt_baseline_one_call_per_unit() -> None:
    from reviewbot.config import ReviewConfig

    def single(schema: str, system: str, user: str) -> str:
        assert schema == "SingleResponse"
        f = finding(22, "SQL injection")
        return json.dumps({"findings": [{**f, "category": "security"}]})

    fake = FakeLLM(single)
    deps = Deps(client=fake, budget=BudgetTracker(Price(1.0, 1.0), cap_usd=1.0))
    result = asyncio.run(run_review(DIFF, deps, config=ReviewConfig(mode="single")))
    assert len(fake.calls) == 1  # no understand call, no per-category passes
    assert result.coverage.complete and result.coverage.passes_total == 1
    assert [(f.line, f.category.value) for f in result.findings] == [(22, "security")]
    assert len(result.raw_findings) == 1


def test_raw_findings_kept_for_offline_ablation() -> None:
    result, _ = run(responder)
    assert len(result.raw_findings) == 4  # includes the low-confidence and invalid ones


def test_pacing_wait_is_per_run_with_shared_pacer() -> None:
    from reviewbot.llm.pacing import NoPacer

    pacer = NoPacer()
    pacer.total_wait_s = 100.0  # earlier runs already waited this long
    fake = FakeLLM(responder)
    deps = Deps(client=fake, budget=BudgetTracker(Price(1.0, 1.0), cap_usd=1.0), pacer=pacer)
    result = asyncio.run(run_review(DIFF, deps))
    assert result.pacing_wait_s == 0.0
