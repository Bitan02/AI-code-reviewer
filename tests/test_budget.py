from datetime import date
from pathlib import Path

import pytest

from reviewbot.llm.budget import (
    BudgetExceededError,
    BudgetTracker,
    Price,
    PricingError,
    append_ledger,
    ledger_total_usd,
    load_price,
    run_cap_usd,
)
from reviewbot.models import Usage

PRICING = Path(__file__).parents[1] / "config" / "pricing.toml"


def test_price_picks_entry_in_effect_on_date() -> None:
    before = load_price(PRICING, "gemini", "gemini-3.8-flash", on=date(2026, 12, 15))
    after = load_price(PRICING, "gemini", "gemini-3.8-flash", on=date(2027, 1, 2))
    assert after.input_per_m == 2 * before.input_per_m


def test_unknown_model_refuses() -> None:
    with pytest.raises(PricingError):
        load_price(PRICING, "groq", "made-up-model")


def test_reservation_blocks_concurrent_overspend() -> None:
    # Each call's worst case is $0.6 (1M output tokens at $0.60/M); cap is $1.
    b = BudgetTracker(Price(0.0, 0.60), cap_usd=1.0)
    r1 = b.reserve(0, 1_000_000)
    with pytest.raises(BudgetExceededError):
        b.reserve(0, 1_000_000)  # would be refused even though nothing is *spent* yet
    b.settle(r1, input_tokens=0, output_tokens=100_000)  # really cost $0.06
    b.reserve(0, 1_000_000)  # now fits: 0.06 + 0.6 <= 1.0
    assert b.usage.calls == 1
    assert b.spent_usd == pytest.approx(0.06)


def test_release_frees_reservation() -> None:
    b = BudgetTracker(Price(0.0, 0.60), cap_usd=1.0)
    r = b.reserve(0, 1_000_000)
    b.release(r)
    b.reserve(0, 1_000_000)


def test_ledger_limits_total_budget(tmp_path: Path) -> None:
    ledger = tmp_path / "ledger.jsonl"
    append_ledger(ledger, run_id="x", kind="t", model="m",
                  usage=Usage(calls=1, cost_usd=5.0))
    assert ledger_total_usd(ledger) == 5.0
    # ₹500 total at ₹100/$ = $5 → already used up.
    with pytest.raises(BudgetExceededError):
        run_cap_usd(run_budget_inr=50, total_budget_inr=500, usd_inr=100, ledger_path=ledger)
    # ₹600 total → ₹100 left, but the per-run cap of ₹50 is smaller.
    cap = run_cap_usd(run_budget_inr=50, total_budget_inr=600, usd_inr=100,
                      ledger_path=ledger)
    assert cap == pytest.approx(0.5)
