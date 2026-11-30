"""Cost tracking with a hard cap.

How the cap works (worth explaining in an interview):
- Before a call we *reserve* its worst-case cost: estimated input tokens plus the full
  max_output_tokens limit. If spent + reserved + this call would exceed the cap, we refuse
  before any money is spent.
- After the call we *settle*: replace the reservation with the real cost from the API's
  usage report.
- Reservations matter because calls run concurrently. Without them, ten tasks could all see
  "₹1 left" at the same moment and all go ahead. (asyncio is single-threaded and reserve()
  never awaits, so no lock is needed.)
- A ledger file adds up every run, so the project-wide budget (₹500) is enforced too.
"""

from __future__ import annotations

import json
import tomllib
from dataclasses import dataclass
from datetime import UTC, date, datetime
from pathlib import Path

from reviewbot.models import Usage


class BudgetExceededError(Exception):
    pass


class PricingError(Exception):
    pass


@dataclass(frozen=True)
class Price:
    input_per_m: float  # USD per 1M input tokens
    output_per_m: float  # USD per 1M output tokens

    def cost(self, input_tokens: int, output_tokens: int) -> float:
        return (input_tokens * self.input_per_m + output_tokens * self.output_per_m) / 1e6


def load_price(path: Path, provider: str, model: str, on: date | None = None) -> Price:
    """Pick the newest price entry for this model that is already in effect on `on`."""
    if provider == "fake":
        return Price(0.0, 0.0)
    on = on or date.today()
    data = tomllib.loads(path.read_text(encoding="utf-8"))
    best: tuple[date, Price] | None = None
    for entry in data.get("model", []):
        if entry["provider"] != provider or entry["id"] != model:
            continue
        eff = date.fromisoformat(entry["effective_from"])
        if eff <= on and (best is None or eff > best[0]):
            best = (eff, Price(float(entry["input"]), float(entry["output"])))
    if best is None:
        raise PricingError(
            f"no price for {provider}:{model} in {path}. Add one (with source and date) "
            "before running, so costs are never guessed."
        )
    return best[1]


@dataclass
class Reservation:
    worst_case_usd: float
    settled: bool = False


class BudgetTracker:
    def __init__(self, price: Price, cap_usd: float) -> None:
        self.price = price
        self.cap_usd = cap_usd
        self.usage = Usage()
        self._reserved_usd = 0.0

    @property
    def spent_usd(self) -> float:
        return self.usage.cost_usd

    def reserve(self, est_input_tokens: int, max_output_tokens: int) -> Reservation:
        worst = self.price.cost(est_input_tokens, max_output_tokens)
        if self.spent_usd + self._reserved_usd + worst > self.cap_usd:
            raise BudgetExceededError(
                f"call refused: worst case ${worst:.5f} would exceed the run cap "
                f"${self.cap_usd:.4f} (spent ${self.spent_usd:.5f}, "
                f"in flight ${self._reserved_usd:.5f})"
            )
        self._reserved_usd += worst
        return Reservation(worst)

    def settle(self, r: Reservation, input_tokens: int, output_tokens: int) -> Usage:
        """Swap the reservation for the real cost. Returns this call's usage."""
        if not r.settled:
            self._reserved_usd -= r.worst_case_usd
            r.settled = True
        call = Usage(calls=1, input_tokens=input_tokens, output_tokens=output_tokens,
                     cost_usd=self.price.cost(input_tokens, output_tokens))
        self.usage.add(call)
        return call

    def release(self, r: Reservation) -> None:
        """The call failed before the provider reported usage: free the reservation."""
        if not r.settled:
            self._reserved_usd -= r.worst_case_usd
            r.settled = True


# ---------------------------------------------------------------- ledger


def ledger_total_usd(path: Path) -> float:
    if not path.exists():
        return 0.0
    total = 0.0
    for line in path.read_text(encoding="utf-8").splitlines():
        if line.strip():
            total += float(json.loads(line)["cost_usd"])
    return total


def append_ledger(path: Path, *, run_id: str, kind: str, model: str, usage: Usage) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    row = {
        "ts": datetime.now(UTC).isoformat(timespec="seconds"),
        "run_id": run_id,
        "kind": kind,
        "model": model,
        "calls": usage.calls,
        "input_tokens": usage.input_tokens,
        "output_tokens": usage.output_tokens,
        "cost_usd": round(usage.cost_usd, 6),
    }
    with path.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(row) + "\n")


def run_cap_usd(*, run_budget_inr: float, total_budget_inr: float, usd_inr: float,
                ledger_path: Path) -> float:
    """The cap for this run: the smaller of the per-run budget and what's left overall."""
    remaining_inr = total_budget_inr - ledger_total_usd(ledger_path) * usd_inr
    cap_inr = min(run_budget_inr, remaining_inr)
    if cap_inr <= 0:
        raise BudgetExceededError(
            f"project budget used up: ₹{total_budget_inr:.0f} total, "
            f"₹{remaining_inr:.2f} left (see {ledger_path})"
        )
    return cap_inr / usd_inr
