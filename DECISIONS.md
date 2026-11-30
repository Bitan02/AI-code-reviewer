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
