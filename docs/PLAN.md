# ReviewBot — Phase 1 Plan

Status: **proposed, waiting for review.** Nothing here is final until it is accepted.
The final version of each choice moves into `DECISIONS.md`.

> **About the prices and limits below.** They come from what I knew as of mid-2026. I did
> **not** check them live in this phase. Before the first paid run we look at the official
> pricing pages and write the numbers we actually saw into `config/pricing.toml`, with the
> date. The cost tracker reads prices only from that file, so a wrong price shows up as a
> one-line fix and never ends up hardcoded in code or the README.

---

## 1. Budget: what ₹500 buys

- ₹500 ≈ **US$5.5–5.7** (at roughly ₹88–90 per dollar; the rate goes in config too).
- **Hard cap in code:** every run gets a budget (for example ₹50 for a benchmark run). Before
  each LLM call, the tracker adds the worst-case cost of that call (input tokens + the
  `max_output_tokens` limit) to what the run has already spent. If the total would go over
  the cap, the run stops cleanly with a warning, saves partial results and never starts the
  call. A ledger file (`runs/ledger.jsonl`) adds up spending across all runs, so the overall
  ₹500 limit is enforced too, not just each run's limit.

**Rough planning estimate (not a metric, just a sanity check that the plan fits):**
one pipeline review ≈ 5 LLM calls × ~3k input + ~500 output tokens ≈ 15k in / 2.5k out.
At Flash-class prices (~$0.30 / 1M in, ~$2.50 / 1M out) that is about **$0.01 per review**.
80 benchmark diffs × 2 reviewer variants + judge calls + reruns comes to about **$2–4**, which
leaves room for development and the live demo. The ablation "with vs without confidence
filter" costs **nothing extra**: we save the unfiltered findings and apply the filter
afterwards, offline.

## 2. Model choice

| Option | Approx. price (verify) | Free tier | Structured output | Notes |
|---|---|---|---|---|
| **Gemini 2.5 Flash** | ~$0.30 in / ~$2.50 out per 1M | Yes, but strict daily request limits (cut in late 2025) | Native JSON-schema `response_schema` | 1M context; good at code |
| Gemini 2.5 Flash-Lite | ~$0.10 in / ~$0.40 out | Yes | Same | Much cheaper, weaker reasoning |
| Groq: `gpt-oss-120b` / Llama 3.3 70B | ~$0.15–0.60 in / ~$0.60–0.80 out | Yes, but low tokens-per-minute (a few thousand TPM on big models) | JSON mode; strict schema only on some models | Very fast; open-weight models |

**Proposal:** **Gemini Flash (paid tier, with our hard cap) for reviews and the judge**,
Flash-Lite as a cheap fallback, all behind one small `LLMClient` interface so switching to
Groq is a config change.

Why:
1. **Reliable structured output.** Gemini enforces a JSON schema on the server side, so we
   send fewer re-asks. We still validate with Pydantic, because we never trust the model.
2. **Free tiers don't work for benchmarks.** Daily request limits (Gemini) or tokens-per-minute
   limits (Groq) would make an 80-diff × multi-call run crawl or fail halfway. The paid tier
   costs a few dollars in total. We **use the free tier during development**, and our retry
   and backoff code gets tested on real 429 errors for free.
3. **Free-tier data usage.** On Google's free tier, prompts may be used to improve their
   products. That is fine for public repos and benchmark data. It is a reason the live App
   should use the paid tier. (Worth knowing in an interview.)
4. **Judge = same family, but validated.** Using a different, stronger judge is cleaner but
   costs more. Instead we **measure** how often the judge agrees with your labels on 20
   cases (agreement % + Cohen's kappa). If agreement is poor, we upgrade the judge model.

## 3. Benchmark dataset

**Proposal: BugsInPy** (Widyasari et al., *ESEC/FSE 2020*): about 490 real, reproducible bugs
from 17 popular Python projects (pandas, keras, scrapy, tornado, black, fastapi, youtube-dl,
luigi, matplotlib, …). Each bug comes with its buggy commit, fixed commit and failing test.

- **Why it fits:** it is citable and peer-reviewed. The bugs are real and the fixes were
  written by the projects' own developers. Most fixes are small and in one place, which
  matches the "fix location ± 3 lines" ground truth. And it is Python, so it matches our stack.
- **How we use it:** for each bug, `diff(fixed → buggy)` = the "PR that introduces the bug".
  The ground truth is the lines the real fix touched, mapped onto the buggy side of the diff.
- **Clean diffs:** ordinary commits from the same 17 projects whose size roughly matches the
  bug diffs. We exclude commits whose message looks like a fix ("fix", "bug", "regression",
  "revert") and commits whose lines were changed again by a fix soon after. Your 10-sample
  check catches what the heuristic misses.
- **License (needs confirming, not confirmed yet):** I believe the BugsInPy repo is under a
  permissive license, but I have not checked it in this phase. Each project also has its own
  license (BSD / MIT / Apache / Unlicense). To stay safe, **the repo does not ship the
  dataset.** It ships a script that downloads it from upstream (pinned commit hashes) and
  builds the diffs locally. We store only metadata (project, commit SHAs, fix lines) and give
  credit.
- **Honest limitations (go in the README):**
  1. *Contamination:* these bugs and fixes have been public since 2020 and are very likely in
     the model's training data. Detection rates may be inflated. Mitigation: report this
     openly, and optionally add a few bugs from after the model's cutoff.
  2. *Synthetic "PR":* a reversed fix is cleaner than a real bug-introducing commit
     (finding the real one needs the noisy SZZ algorithm). Our diffs are smaller and more
     focused than real PRs, so they are a bit easier to review.
- **Alternative:** SWE-bench Verified (MIT, 500 human-checked tasks). Bigger patches, more
  feature-like and even more contaminated, so it is a backup option, not the main dataset.

## 4. Hosting

Two ways to deliver, because they cover each other's weak spots:

| | Hugging Face Spaces (Docker) | Render free web service |
|---|---|---|
| Sleep | After ~48 h of no traffic | After ~15 min of no traffic, ~1 min cold start |
| Cost | Free CPU basic (2 vCPU / 16 GB) | Free, ~750 instance-hours/month |
| Disk | Not persistent on the free tier | Not persistent on the free tier |
| Secrets | Space secrets | Env vars |

**Proposal: Hugging Face Spaces (Docker)** for the GitHub App webhook and the web demo page.
It sleeps far less, which matters when a recruiter clicks a link days later, and it is a
natural place for an AI portfolio. **Plus a GitHub Action**, which needs no server at all.

Reliability consequences we design for (and get good interview stories from):
- **GitHub webhooks time out after 10 s.** The handler checks the signature, queues the job
  and returns `202` right away. The review runs in the background.
- **Cold start / missed deliveries:** GitHub does not retry failed deliveries on its own. On
  startup (and on a timer) the App calls GitHub's "list deliveries" API and asks GitHub to
  resend the ones that failed.
- **No persistent disk → idempotency through GitHub itself.** Each review posted contains a
  hidden marker `<!-- reviewbot:v1 head_sha=… -->`. Before posting, we check whether a review
  with that marker already exists for this commit. We also keep an in-memory cache of
  `X-GitHub-Delivery` IDs. No database needed, and the check still works after a restart.

## 5. Orchestration: hand-written, no framework

An explicit pipeline: `fetch → plan → understand → specialists → aggregate → post`. Each stage
is a plain function, `(RunState) -> RunState`. `RunState` is a Pydantic model that records
findings, token usage, timings and **which units failed** for each stage. No LangChain or
LangGraph: we have six fixed stages, no loops and no tool calls, so a framework would add
abstraction without adding power, and it would make the "explain every step" goal harder.
Specialist passes over the units run concurrently with a semaphore (asyncio), so the
concurrency is something we can see and limit.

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
│   │   ├── client.py        # LLMClient protocol + Gemini impl + FakeLLM for tests
│   │   ├── structured.py    # call → Pydantic validate → re-ask with error
│   │   └── budget.py        # token/cost tracking, hard cap, ledger
│   ├── prompts/             # one file per stage; untrusted-data wrapping lives here
│   ├── pipeline/
│   │   ├── stages.py        # understand, specialists, aggregate
│   │   ├── runner.py        # the explicit state machine
│   │   └── single_prompt.py # ablation baseline
│   ├── github/
│   │   ├── api.py           # fetch PR, post review, retries
│   │   └── webhook.py       # signature check, delivery dedupe
│   ├── app/                 # FastAPI: webhook + web demo page
│   ├── cli.py               # `reviewbot review file.diff --out findings.json`
│   └── logging.py           # structured JSON logs (structlog)
├── benchmark/
│   ├── build_dataset.py     # BugsInPy → bug diffs + clean diffs
│   ├── run.py               # run reviewer variants, save raw findings
│   ├── judge.py             # LLM judge + judge validation vs human labels
│   ├── metrics.py           # detection, FP/clean PR, precision, cost, latency
│   ├── data/                # metadata only (git-ignored diffs)
│   └── results/             # committed result JSON that the README tables are built from
├── action/action.yml        # reusable GitHub Action
├── config/pricing.toml      # model prices + source URL + date checked
├── tests/                   # pytest: parsing, chunking, aggregation, injection, huge diffs
├── docs/                    # PLAN.md, FAILURE_HANDLING.md, WHAT_BROKE.md
├── DECISIONS.md
├── Dockerfile               # for HF Spaces
├── .env.example
└── pyproject.toml           # uv-managed; ruff + mypy + pytest
```

**README numbers rule:** `benchmark/metrics.py` writes `benchmark/results/*.json` and
`scripts/render_readme_tables.py` builds the tables from those files. No number is typed by
hand.

## 7. Phase 1 open questions for you

1. Model: Gemini Flash (paid, capped) as proposed, or Groq-first?
2. Hosting: HF Spaces as proposed, or Render?
3. Should I check the prices, free-tier limits, the BugsInPy license and the host limits live
   at the start of Phase 2 (web search), and record what I find in `config/pricing.toml` /
   `DECISIONS.md`?
