# Decisions

One short entry per technical choice: context, options, decision, trade-off.
Status is **Proposed** until reviewed, then **Accepted**. Facts checked 2026-12-01 (see docs/PLAN.md sources).

## D1. LLM provider and model — Proposed (revised after live check)
- **Context:** ₹500 (~$5.6) total LLM budget; need reliable structured output; ~80 diffs × several variants. Gemini 2.5 Flash (first proposal) was deprecated and silently rerouted to 3.5 Flash-Lite on 2026-12-01; Gemini 3.8 Flash doubles in price on 2027-01-01.
- **Options:** Groq gpt-oss-120b ($0.15/$0.60, strict JSON schema), Gemini 3.5 Flash-Lite ($0.30/$2.50), Gemini 3.8 Flash ($0.75/$3.75 → $1.50/$7.50).
- **Decision:** reviewer = Groq `openai/gpt-oss-120b`; judge = `gemini-3.5-flash-lite` (different family); Flash-Lite also the fallback reviewer. Exact model IDs pinned and the served model name logged.
- **Trade-off:** Groq's free tier allows 8,000 tokens/minute (confirmed by a real 429 on 2026-12-01; the docs disagreed), so calls must be paced; two providers means two clients to maintain.

## D2. Benchmark dataset — Proposed (revised after live check)
- **Context:** need real, citable bugs with known fix locations, plus clean diffs. BugsInPy has no LICENSE file.
- **Options:** BugsInPy, SWE-bench Verified, hand-made bugs.
- **Decision:** BugsInPy used only as an index (project + commit SHAs); diffs rebuilt from the openly licensed upstream repos; nothing from BugsInPy or upstream code is committed.
- **Trade-off:** dataset build needs cloning 17 repos; likely training-data contamination and "cleaner than real" diffs, documented as limitations.

## D3. Hosting — Proposed (revised after live check)
- **Context:** HF Docker/Gradio CPU Spaces now need a paid plan. Render free sleeps after 15 min with ~1 min cold start; GitHub webhooks time out in 10 s and are not auto-retried.
- **Options:** Render free, HF Spaces (paid), GitHub Action only.
- **Decision:** Render free for App webhook + web demo; scheduled GitHub workflow redelivers failed webhooks; idempotency via hidden marker in GitHub; GitHub Action as a serverless second channel.
- **Trade-off:** first review after idle arrives up to ~10 min late; 512 MB RAM limits concurrency.

## D4. Orchestration — Proposed
- **Context:** six fixed stages, must be explainable line by line.
- **Options:** LangGraph/LangChain, hand-written pipeline.
- **Decision:** hand-written state machine over a Pydantic `RunState`, with an asyncio semaphore and token pacer.
- **Trade-off:** we write retries/concurrency ourselves in exchange for full transparency.

## D5. Chunking (review units) — Proposed
- **Context:** large diffs must be reviewed in pieces, never silently truncated; each LLM call should stay small and cheap.
- **Options:** one call per file; one call per hunk; greedy packing up to a token budget.
- **Decision:** pack whole files greedily into units of ~3,000 estimated tokens; split oversized files at hunk boundaries and oversized hunks into line windows overlapping by 5 lines. Binary/deleted files are listed as "not reviewed". A test asserts every added line lands in some unit.
- **Trade-off:** a bug whose two halves sit in different units may be missed (the "understand" summary partly compensates); token counts are estimated at 3 chars/token, which over-estimates on purpose.

## D6. Line numbers printed next to the code — Proposed
- **Context:** every finding must point at an exact line; models are poor at deriving line numbers from `@@` headers.
- **Options:** send the raw diff and trust the model; send numbered lines.
- **Decision:** render each diff line with its new-file line number; removed lines get none; extra context lines are marked `~` and are not commentable. The aggregator then drops any finding whose line isn't in the diff.
- **Trade-off:** ~10% more input tokens per call.

## D7. Plain HTTP instead of vendor SDKs — Proposed
- **Context:** retries and timeouts are part of our reliability design.
- **Options:** official SDKs (google-genai, groq), plain httpx.
- **Decision:** httpx against the REST APIs, one small client per provider behind an `LLMClient` protocol, plus a `FakeLLM` for tests.
- **Trade-off:** we track API changes ourselves; in exchange there are no hidden retry layers and every request is readable.

## D8. Retries, pacing and re-asks — Proposed
- **Context:** free-tier rate limits (Groq: 8K tokens/min), transient 5xx, occasional invalid model output.
- **Options:** retry-only; client-side pacing + retry; queue service.
- **Decision:** sliding-window pacer (tokens + requests per minute) before every call; retries only for 429/5xx/timeouts/network, waiting max(exponential backoff with jitter, server's Retry-After), giving up if the server asks for more than 60 s; one re-ask with the validation error attached.
- **Trade-off:** pacing makes reviews slower (~60 s for a small diff on the free tier) but turns 429s from routine into rare.

## D9. Prompt-injection defence in layers — Proposed
- **Context:** PR content is attacker-controlled and may address the model directly.
- **Options:** rely on the model's instruction-following; input filtering only; layered.
- **Decision:** (1) instructions only in the system message, PR content in nonce-delimited untrusted blocks, fake markers defused; (2) deterministic regex detector that adds a confidence-1.0 security finding regardless of what the model says; (3) output sanitizer (no `<!--`, no `@mentions`, length caps); (4) the model has no tools and cannot approve or merge.
- **Trade-off:** the regex can be evaded by rephrasing and may false-alarm on code that discusses prompts (e.g. an LLM app); it is a tripwire, not the only defence.

## D10. Idempotency without a database — Proposed
- **Context:** free hosts have no persistent disk; GitHub may deliver a webhook twice.
- **Options:** database/Redis; in-memory only; marker stored in GitHub.
- **Decision:** in-memory delivery-ID dedupe for the common case + hidden `<!-- reviewbot:v2 head_sha=… status=complete|partial -->` marker in each posted review, checked before posting. Only a *complete* review marks a commit as done, so an incomplete one never blocks a retry (v1 had no status; changed after the first live run, see WHAT_BROKE). The sanitizer guarantees model text can never contain `<!--`, so the marker can't be forged by a PR.
- **Trade-off:** one extra GitHub API call per review to list existing reviews.

## D11. Benchmark case construction — Proposed
- **Context:** detection must be scored against a known location; false alarms need comparable bug-free diffs.
- **Options:** all BugsInPy bugs; random sample; filtered, stratified sample.
- **Decision:** bugs whose fix touches exactly one non-test `.py` file with 1–12 changed lines; round-robin across projects (max 3 each, seed 42). PR = `git diff fixed buggy -- file` (tests excluded so they don't give the bug away). Truth = head-side lines the fix replaced; for a fix that only *added* code, the context lines around the deletion. Clean case per bug: a commit from the ~300 before it, one non-test `.py` file, 1–12 changed lines, real code (not comment-only), no fix-like message, not the bug's file, and no fix-like commit to that file in the next 10 commits. After the first human sample check: code change must show in the Python syntax tree with docstrings removed (`ast`, parse only, never executed), release/version-bump commits excluded, wider fix-word list, and truth lines taken from a whitespace-insensitive diff.
- **Trade-off:** small single-file bugs are easier than real multi-file bugs, so detection on this benchmark is an upper bound; "clean" is a heuristic (a clean commit could still contain an undiscovered bug), which is why a human checks samples.

## D12. Benchmark scoring and ablations — Proposed
- **Context:** need detection, noise and cost numbers that anyone can re-run; LLM confidences turned out to be uncalibrated (all 0.7–1.0); diffs are small (median 7 commentable lines).
- **Options:** location-only scoring; LLM judge; human labels for everything. Confidence filter on/off vs threshold sweep.
- **Decision:** caught = finding within ±3 lines of the fix AND an LLM judge (Gemini, different family from the reviewer) agrees the explanation matches the real fix; judge validated on 20 human-labelled cases (agreement + Cohen's kappa). Exact-line hits reported separately. Every comment on a clean PR is a false alarm; precision is strict (unmatched comments on bug PRs count against it). The judge prompt states that the reviewer saw the bug-introducing change (the fix reversed); v1 lacked this and was replaced by v2 after reading its reasons, with both versions' verdicts published and both scored against the human labels. The confidence ablation is a threshold sweep re-filtered offline from saved raw findings (no extra LLM cost). 95% Wilson intervals on detection because n=40. **As executed:** the 20 validation labels were written by Claude Opus 5.5 (an AI model) at the author's request, not by a human. `judge_validation.py score` now requires `--labeler` and publishes who labelled, so the README states this; it measures agreement between two models, which is weaker than human validation.
- **Trade-off:** judge errors flow into detection (hence the validation); strict precision undercounts comments that point at other real issues; choosing a threshold from this sweep and reporting it on the same data would overfit, so the product default stays 0.6 unless chosen on a held-out split.

## D13. Two delivery channels, one code path — Proposed
- **Context:** a portfolio bot must be easy to try, but a real bot needs its own identity and works on fork PRs; Render free sleeps and GitHub webhooks time out after 10 s.
- **Options:** GitHub Action only; App only; both.
- **Decision:** both, sharing `review_pull_request`. The App server answers the webhook in milliseconds (validate → queue → 202) and reviews in one background worker; a scheduled workflow redelivers failed deliveries; the review marker makes repeats harmless. One worker because the LLM rate limit is per API key and the free host has 512 MB.
- **Trade-off:** two things to document and test; a review after an idle period can arrive up to ~30 min late (next sweeper run).

## D14. What the bot is allowed to do — Proposed
- **Context:** model output is influenced by untrusted PR text; a public App can be installed by anyone.
- **Options:** request changes / approve based on severity; comment only.
- **Decision:** reviews are always `event=COMMENT` (never approve or block); minimal App permissions (PR write, contents read); an owner allow-list that fails closed; PR code is never checked out or executed.
- **Trade-off:** the bot can't enforce anything; a human decides. That is the right default for a tool with measured false alarms.

## D15. Web framework and JWT library — Proposed
- **Context:** the orchestration is hand-written (D4); the HTTP server and RS256 signing are not where the project's value is.
- **Options:** stdlib `http.server`; Starlette; FastAPI; hand-rolled RSA signing vs PyJWT.
- **Decision:** FastAPI + uvicorn (async, matches our asyncio pipeline, well known, testable with `TestClient`); PyJWT with `cryptography` for the App JWT (writing RSA signing yourself is how security bugs happen).
- **Trade-off:** ~10 more transitive dependencies; pinned in `uv.lock`.
