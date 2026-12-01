"""Turn a ReviewResult into GitHub review text. Pure functions (no network), fully tested.

Two outputs:
- the summary (review body): status first, so an incomplete review can't be mistaken for a
  clean one; then findings, what was not reviewed, and cost/tokens/time;
- one inline comment per kept finding, on its exact file and line.

Everything the model wrote passes through `clean_text` (no "<!--", no @mentions, length
caps), so only this code can put our idempotency marker in a review.
"""

from __future__ import annotations

import re
from typing import Any

from reviewbot.github.webhook import review_marker
from reviewbot.models import Finding, ReviewResult, Severity
from reviewbot.pipeline.sanitize import clean_text

BODY_LIMIT = 60_000  # GitHub's hard limit is 65,536 characters
SEVERITY_ICON = {Severity.CRITICAL: "🔴", Severity.HIGH: "🟠", Severity.MEDIUM: "🟡",
                 Severity.LOW: "⚪"}


def _cell(text: str) -> str:
    """Safe inside a markdown table cell."""
    return clean_text(text, 160).replace("|", "\\|").replace("\n", " ")


def public_error(error: str) -> str:
    """A short, public-safe reason for a failed pass.

    Raw provider errors can contain account details (e.g. Groq's organization ID) and are
    long; the full text stays in the logs and the JSON result, never in a public comment."""
    low = error.lower()
    if "budgetexceeded" in low or ("budget" in low and "exceed" in low):
        return "cost cap for this review reached"
    if "429" in error or "rate limit" in low:
        daily = any(h in low for h in ("per day", "(tpd)", "(rpd)", "daily"))
        return ("LLM provider's daily limit reached; re-run later" if daily
                else "LLM provider rate limit; re-run later")
    if "deadline" in low:
        return "review time limit reached"
    if "validation" in low or "invalid" in low:
        return "model returned invalid output twice"
    if "timeout" in low or "network" in low:
        return "LLM provider unreachable or timed out"
    m = re.search(r"HTTP (\d{3})", error)
    return f"LLM provider error (HTTP {m.group(1)})" if m else "internal error (see logs)"


def _fence(code: str) -> str:
    """A code block whose fence is longer than any backtick run inside it, so model text
    can't close the block early and inject markdown."""
    longest = max((len(m) for m in re.findall(r"`+", code)), default=0)
    ticks = "`" * max(3, longest + 1)
    return f"{ticks}\n{code}\n{ticks}"


def comment_body(f: Finding) -> str:
    sev = Severity(f.severity)
    origin = ("deterministic check (not the model)" if f.source == "rule"
              else f"model confidence {f.confidence:.2f}")
    return (
        f"**{SEVERITY_ICON[sev]} {sev.value.capitalize()} · {f.category.value.replace('_', ' ')}"
        f"** — {clean_text(f.title, 200)}\n\n"
        f"{clean_text(f.explanation, 1500)}\n\n"
        f"**Suggested fix**\n\n{_fence(clean_text(f.suggested_fix, 1500))}\n\n"
        f"<sub>ReviewBot · {origin}</sub>"
    )


def inline_comments(findings: list[Finding]) -> list[dict[str, Any]]:
    # side=RIGHT + line = new-file line number: exactly what the aggregator validated.
    return [{"path": f.file, "line": f.line, "side": "RIGHT", "body": comment_body(f)}
            for f in findings]


def summary_body(result: ReviewResult, *, head_sha: str, inline_ok: bool = True,
                 unreviewed_files: list[str] | None = None) -> str:
    """`inline_ok=False` means GitHub rejected the inline comments, so every finding is
    written out in full here instead (nothing is lost)."""
    cov = result.coverage
    unreviewed_files = unreviewed_files or []
    complete = cov.complete and not unreviewed_files
    out: list[str] = [review_marker(head_sha, complete=complete), "## ReviewBot review", ""]

    if complete:
        out.append(f"✅ **Complete** — all {cov.passes_total} review passes over "
                   f"{cov.units_total} part(s) of the diff finished.")
    else:
        out.append("⚠️ **Incomplete review** — some code was **not** reviewed (listed "
                   "below). No comments there does not mean no problems.")
    if cov.injection_suspected:
        out.append("\n🛡️ **Possible prompt injection**: this PR contains text that tries to "
                   "instruct an AI reviewer. It was treated as data; see the security "
                   "finding.")

    if result.intent is not None:
        out += ["", f"**What this PR does (as understood):** "
                    f"{clean_text(result.intent.summary, 600)}"]

    out += ["", f"### Findings ({len(result.findings)})"]
    if not result.findings:
        out.append("No issues above the confidence threshold "
                   f"({result.settings.get('confidence_threshold')}).")
    else:
        out += ["", "| | Category | Location | Issue |", "|---|---|---|---|"]
        for f in result.findings:
            out.append(f"| {SEVERITY_ICON[Severity(f.severity)]} | "
                       f"{f.category.value.replace('_', ' ')} | `{_cell(f.file)}:{f.line}` | "
                       f"{_cell(f.title)} |")
        if not inline_ok:
            out += ["", "_GitHub did not accept inline comments for this diff, so the "
                        "findings are written out here:_"]
            for f in result.findings:
                out += ["", f"#### `{_cell(f.file)}:{f.line}`", comment_body(f)]

    not_reviewed = [f"- `{_cell(s.path)}`: {_cell(s.reason)}" for s in cov.skipped_files]
    not_reviewed += [f"- `{_cell(p)}`: GitHub returned no patch (binary or too large)"
                     for p in unreviewed_files]
    not_reviewed += [
        f"- {_cell(x.stage)} {_cell(x.category.value if x.category else '')} "
        f"{_cell(', '.join(x.files))}: {public_error(x.error)}" for x in cov.failures]
    if not_reviewed:
        out += ["", "### Not reviewed", *not_reviewed[:50]]
        if len(not_reviewed) > 50:
            out.append(f"- … and {len(not_reviewed) - 50} more")

    u = result.usage
    out += ["", f"<sub>{_cell(result.model)} · {u.calls} LLM calls · "
                f"{u.input_tokens:,}+{u.output_tokens:,} tokens · ₹{result.cost_inr:.3f} · "
                f"{result.duration_ms / 1000:.0f}s · run {result.run_id} · "
                f"comments only, never approves or blocks</sub>"]
    body = "\n".join(out)
    if len(body) > BODY_LIMIT:
        body = body[: BODY_LIMIT - 40] + "\n\n… (truncated: GitHub size limit)"
    return body
