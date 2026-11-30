# Decisions

One short entry per technical choice: context, options, decision, trade-off.
Status is **Proposed** until reviewed, then **Accepted**.

## D1. LLM provider and model — Proposed
- **Context:** ₹500 total LLM budget, need reliable structured JSON output, benchmark of ~80 diffs × several variants.
- **Options:** Gemini Flash, Gemini Flash-Lite, Groq-hosted open models (gpt-oss, Llama).
- **Decision:** Gemini Flash on paid tier with a hard spending cap; free tier during development; provider hidden behind an `LLMClient` interface.
- **Trade-off:** small real spend vs. free-tier rate limits that would break benchmark runs; vendor lock-in reduced by the interface.

## D2. Benchmark dataset — Proposed
- **Context:** need real, citable bugs with known fix locations, plus clean diffs for false alarms.
- **Options:** BugsInPy, SWE-bench Verified, hand-made bugs.
- **Decision:** BugsInPy; bug diff = reverse of the developer fix; dataset rebuilt by script, not redistributed.
- **Trade-off:** likely training-data contamination and "cleaner than real" diffs; documented as limitations.

## D3. Hosting — Proposed
- **Context:** GitHub App needs an always-reachable HTTPS webhook; free hosts sleep and have no persistent disk.
- **Options:** Hugging Face Spaces (Docker), Render free, GitHub Action only.
- **Decision:** HF Spaces for App + web demo; GitHub Action as a serverless second channel.
- **Trade-off:** cold starts can miss webhooks → handled by redelivering failed deliveries; idempotency stored in GitHub (hidden marker) instead of a database.

## D4. Orchestration — Proposed
- **Context:** six fixed stages, must be explainable line by line.
- **Options:** LangGraph/LangChain, hand-written pipeline.
- **Decision:** hand-written state machine over a Pydantic `RunState`.
- **Trade-off:** we write retries/concurrency ourselves (~a few hundred lines) in exchange for full transparency.
