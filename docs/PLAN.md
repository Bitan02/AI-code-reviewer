# ReviewBot — Phase 1 Plan

Status: **proposed, waiting for review.** Final choices move into `DECISIONS.md`.

Prices, limits and licenses below were **checked live on 2026-12-01** (sources at the bottom).
Prices live in `config/pricing.toml` with source URL and check date; the cost tracker reads
only that file.

---

## 1. Budget: what ₹500 buys

- ₹500 ≈ **US$5.6** at ₹89/$ (rate is configurable).
- **Hard cap in code:** before each LLM call the tracker adds the call's worst-case cost
  (input tokens + `max_output_tokens`) to what the run has spent; if that would cross the run
  budget, the call is not made, the run stops with a warning and saves partial results. A
  ledger (`runs/ledger.jsonl`) sums all runs so the overall ₹500 is enforced too.
- **Reasoning tokens are billed as output** on every model below, so every call sets an
  explicit output/reasoning limit. Otherwise a "thinking" model can quietly multiply costs.

**Planning estimate (not a metric):** one pipeline review ≈ 5 calls ≈ 15k input + 2.5k output
tokens.

| Model | $/review (est.) | 160 benchmark reviews |
|---|---|---|
| Groq `gpt-oss-120b` ($0.15 / $0.60) | ~$0.004 | ~$0.6 |
| Gemini 3.5 Flash-Lite ($0.30 / $2.50) | ~$0.011 | ~$1.8 |
| Gemini 3.8 Flash (now $0.75 / $3.75; **$1.50 / $7.50 from 1 Jan 2027**) | ~$0.021 → ~$0.042 | ~$3.4 → ~$6.7 ❌ |

The confidence-filter ablation costs nothing extra (applied offline to saved findings).

## 2. Model choice — changed after live check

What the live check changed:
- **Gemini 2.5 Flash (my first proposal) is deprecated.** From today, 2026-12-01, requests to
  it are silently routed to `gemini-3.5-flash-lite`. That alone is a lesson: **pin exact model
  IDs and log the model name the API reports back**, or your benchmark numbers can change
  under you without any code change.
- Gemini 3.8 Flash doubles in price on 1 Jan 2027, which would put our benchmark near the
  whole budget.
- Gemini free tier: Google's page no longer publishes per-model free limits (only in AI
  Studio); developer reports say ~20 requests/day for 3.8 Flash. Free-tier prompts **are used
  to improve Google products**; paid-tier prompts are not.
- Groq `gpt-oss-120b`: $0.15 / $0.60, 131k context, and **strict JSON-schema structured
  outputs (constrained decoding)** — the model physically cannot produce off-schema JSON.
  Llama models on Groq only get loose JSON mode and now show "Contact sales" pricing.
- Groq limits: the rate-limits table shows **30 RPM / 8K TPM / 200K tokens per day** for
  gpt-oss-120b, while the models page says 250K TPM / 1K RPM. The two official pages
  disagree; the true numbers for our account are on the Groq console. 8K TPM would throttle a
  benchmark, so we assume the strict numbers and build rate-limit-aware pacing.

**New proposal:**
- **Reviewer: Groq `openai/gpt-oss-120b`.** About 3× cheaper than the next option, strict
  schema enforcement, open-weight (a pinned model nobody can silently swap), and very fast.
- **Judge: Gemini `gemini-3.5-flash-lite` (paid tier).** A *different model family* from the
  reviewer, so the judge is less likely to favour explanations written in its own style
  (self-preference bias). Judge calls are small, so cost is minor. We still validate the
  judge against your 20 labels (agreement % + Cohen's kappa).
- **Fallback reviewer:** `gemini-3.5-flash-lite`, behind the same `LLMClient` interface — also
  useful if Groq's daily token cap blocks a run.
- Development: free tiers; our retry/backoff code gets exercised on real 429s.

## 3. Benchmark dataset — license problem found

**BugsInPy** (`github.com/soarsmu/BugsInPy`): 17 projects — PySnooper, ansible, black,
cookiecutter, fastapi, httpie, keras, luigi, matplotlib, pandas, sanic, scrapy, spacy,
thefuck, tornado, tqdm, youtube-dl. Each bug folder has `bug.info`, `bug_patch.txt`, test
scripts. The paper is *Widyasari et al., "BugsInPy: A Database of Existing Bugs in Python
Programs to Enable Controlled Testing and Debugging Studies", ESEC/FSE 2020* (venue/year
from my knowledge; the repo README shows only the title — we'll cite via DOI in Phase 4).

**License: the repo has no LICENSE file** (checked: 404). No license means "all rights
reserved" by default, so we must **not copy BugsInPy's files into our repo**.

What we do instead:
- Use BugsInPy only as an **index**: project name, buggy commit SHA, fixed commit SHA.
  Commit hashes are facts, not creative work.
- Our script clones the **upstream projects themselves** (all openly licensed: BSD / MIT /
  Apache / Unlicense etc.) and computes `diff(fixed → buggy)` from their git history. The
  ground truth (fix lines) comes from that same upstream diff.
- The repo stores only our derived metadata (IDs, SHAs, line numbers) plus attribution, never
  BugsInPy files or upstream code. Diffs are built locally and git-ignored.
- I'm not a lawyer; this is the conservative reading, and it goes in DECISIONS.md.

Unchanged: clean diffs from the same projects; contamination and "reversed fix is cleaner
than a real PR" listed as limitations. Backup dataset: SWE-bench Verified (license to be
checked before use).

## 4. Hosting — changed after live check

- **Hugging Face Spaces is out:** creating a **Docker** (or Gradio CPU) Space now **requires
  a paid PRO plan**. Free accounts get only static Spaces and 2 ZeroGPU Gradio Spaces —
  neither can host a webhook server cleanly.
- **Render free web service is in:** 0.1 CPU / 512 MB RAM, spins down after **15 min** idle,
  **~1 min** cold start, 750 instance-hours/month, no persistent disk, may restart any time.

The hard problem: **GitHub webhooks time out after 10 s and are never retried
automatically.** A sleeping Render service takes ~60 s to wake, so the first webhook after
idle *will* fail.

Design:
1. Webhook handler: verify signature → queue → return `202` immediately (review runs in
   background).
2. **Redelivery sweeper:** a scheduled GitHub Actions workflow (free, every ~10 min) calls
   GitHub's "list deliveries" API for the App and redelivers failed ones. A failed delivery
   also wakes Render up, so the redelivery lands on a warm server. Redeliveries keep the same
   `X-GitHub-Delivery` ID → our dedupe still works.
3. **Idempotency without a database:** hidden marker `<!-- reviewbot:v1 head_sha=… -->` in
   each posted review; check for it before posting. Survives restarts and redeploys.
4. **512 MB RAM** → stream/limit diff sizes, one review at a time on the server (bounded queue).
5. **GitHub Action** as the second channel: runs in the user's own CI, no server, no cold
   start. The demo repo can show both.

The web demo page is served by the same Render app (with rate limits and max diff size).

## 5. Orchestration: hand-written, no framework

Explicit pipeline `fetch → plan → understand → specialists → aggregate → post`; each stage is
a function `(RunState) -> RunState`, with `RunState` a Pydantic model that records findings,
token usage, timings and which units failed. No LangChain/LangGraph: six fixed stages, no
loops, no tool calls — a framework adds abstraction without adding power. Specialist passes
run concurrently under an asyncio semaphore **plus a token-per-minute pacer** (needed for
Groq's TPM limit).

## 6. Repo structure (proposed)

```
reviewbot/
├── src/reviewbot/
│   ├── models.py            # Pydantic: Finding, ReviewUnit, RunState, ReviewResult
│   ├── config.py            # settings from env (pydantic-settings)
│   ├── diff/
│   │   ├── parse.py         # unified diff → files/hunks with real line numbers
│   │   └── chunk.py         # plan stage: hunks → review units within token budget
│   ├── llm/
│   │   ├── client.py        # LLMClient protocol + Groq + Gemini + FakeLLM for tests
│   │   ├── structured.py    # call → Pydantic validate → re-ask with error
│   │   ├── budget.py        # cost tracking from pricing.toml, hard cap, ledger
│   │   └── pacing.py        # requests/tokens-per-minute limiter
│   ├── prompts/             # one file per stage; untrusted-data wrapping lives here
│   ├── pipeline/
│   │   ├── stages.py        # understand, specialists, aggregate
│   │   ├── runner.py        # the explicit state machine
│   │   └── single_prompt.py # ablation baseline
│   ├── github/
│   │   ├── api.py           # fetch PR, post review, retries
│   │   ├── webhook.py       # signature check, delivery dedupe
│   │   └── redeliver.py     # failed-delivery sweeper (run from a scheduled workflow)
│   ├── app/                 # FastAPI: webhook + web demo page
│   ├── cli.py               # `reviewbot review file.diff --out findings.json`
│   └── logging.py           # structured JSON logs
├── benchmark/
│   ├── build_dataset.py     # BugsInPy index + upstream git → bug diffs + clean diffs
│   ├── run.py               # run reviewer variants, save raw findings
│   ├── judge.py             # LLM judge + judge validation vs human labels
│   ├── metrics.py           # detection, FP/clean PR, precision, cost, latency
│   ├── data/                # our metadata only (diffs git-ignored)
│   └── results/             # committed result JSON → README tables
├── action/action.yml        # reusable GitHub Action
├── .github/workflows/       # CI tests + redelivery sweeper
├── config/pricing.toml      # prices + source + date checked
├── tests/
├── docs/                    # PLAN.md, FAILURE_HANDLING.md, WHAT_BROKE.md
├── DECISIONS.md
├── Dockerfile / render.yaml
├── .env.example
└── pyproject.toml           # uv; ruff + mypy + pytest
```

README tables are generated from `benchmark/results/*.json` by a script; no number is typed
by hand.

## Sources (checked 2026-12-01)

- Gemini pricing: https://aistudio.google.com/docs/pricing (redirected from ai.google.dev)
- Gemini rate limits: https://aistudio.google.com/docs/rate-limits
- Gemini free-tier report (forum, not official): https://discuss.ai.google.dev/t/gemini-3-8-flash-free-tier-20-rpd-is-too-limited-for-practical-evaluation/180609
- Groq models & prices: https://console.groq.com/docs/models
- Groq rate limits: https://console.groq.com/docs/rate-limits
- Groq structured outputs: https://console.groq.com/docs/structured-outputs
- BugsInPy: https://github.com/soarsmu/BugsInPy
- HF Spaces: https://huggingface.co/docs/hub/spaces-overview , https://huggingface.co/docs/hub/spaces-gpus
- Render free tier: https://render.com/docs/free
- GitHub webhooks: https://docs.github.com/en/webhooks/using-webhooks/handling-failed-webhook-deliveries , https://docs.github.com/en/webhooks/using-webhooks/best-practices-for-using-webhooks
