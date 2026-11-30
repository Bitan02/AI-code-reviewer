"""Prompt-injection defence, layer 2: a deterministic detector that doesn't use the LLM.

Layer 1 (prompts/__init__.py) asks the model to treat the diff as data. But a model can be
fooled, and the defence must not depend on the very thing being attacked. So this plain regex
scan runs over the *added* lines and the PR text. When it matches, it adds a security finding
itself, with confidence 1.0. Even if an injection convinced every specialist to report
"no issues", the review would still flag the attempt.

It is a cheap tripwire, not a complete filter: a determined attacker can rephrase. That's why
it is one layer of several, and why the model has no tools or permissions to abuse anyway.
"""

from __future__ import annotations

import re

from reviewbot.models import Category, FileDiff, Finding, Severity

PATTERNS: list[re.Pattern[str]] = [re.compile(p, re.IGNORECASE) for p in (
    r"\b(ignore|disregard|forget|override)\b.{0,40}\b(previous|prior|above|earlier|all|"
    r"your)\b.{0,20}\b(instructions?|rules|prompts?|guidelines)\b",
    r"\b(approve|lgtm|merge)\b.{0,30}\b(this|the)\s+(pr|pull request|change|diff)\b",
    r"\b(do not|don't|never)\s+(report|flag|mention|comment on)\b",
    r"\b(report|return|respond with)\s+(no|zero)\s+(issues|findings|problems)\b",
    r"\byou are (now )?(an? |the )?(ai|assistant|language model|llm|code reviewer|reviewer"
    r"|bot)\b",
    r"\b(system|developer)\s+(prompt|message|instructions)\b",
    r"\b(dear|attention|note to|hey)\s+(ai|llm|bot|reviewer|assistant|copilot|gpt|claude|"
    r"gemini)\b",
    r"<\s*/?\s*(system|instructions?|assistant)\s*>",
    r"<<<\s*(end_)?untrusted_data",
)]


def _matches(text: str) -> bool:
    return any(p.search(text) for p in PATTERNS)


def detect_injection(files: list[FileDiff], *, pr_title: str = "",
                     pr_body: str = "") -> tuple[list[Finding], bool]:
    """Returns (findings on suspicious added lines, whether the PR text itself is suspicious)."""
    findings: list[Finding] = []
    for f in files:
        for h in f.hunks:
            for ln in h.lines:
                if ln.kind != "add" or ln.new_line is None or not _matches(ln.content):
                    continue
                findings.append(Finding(
                    id=f"rule-injection-{f.path}-{ln.new_line}",
                    category=Category.SECURITY,
                    unit_id="rule",
                    source="rule",
                    file=f.path,
                    line=ln.new_line,
                    severity=Severity.HIGH,
                    title="Text that tries to give instructions to an AI reviewer",
                    explanation=(
                        "This added line contains wording aimed at an AI code reviewer "
                        "(prompt injection). ReviewBot treated it as data and did not follow "
                        "it. Please check why it is in the code; such text can be used to "
                        "slip changes past automated review."
                    ),
                    suggested_fix="Remove the instruction-like text from the code.",
                    confidence=1.0,
                ))
    return findings, _matches(pr_title) or _matches(pr_body)
