# ReviewBot

An agentic, multi-stage AI code reviewer for GitHub pull requests. It posts inline comments
for **security holes, error handling, missing tests and logic bugs**, each on an exact file
and line. Its quality is **measured on real historical bugs**: bugs caught, false alarms on
bug-free changes, cost and latency, all reproducible from scripts in this repo.

- Runs as a **GitHub Action** or a **GitHub App** (FastAPI server on Render's free plan).
- Hand-written pipeline (no agent framework), Pydantic-validated LLM output, hard ₹ budget cap.
- Reliability: retries, rate-limit pacing, timeouts, idempotent posting, and partial
  failures reported, never hidden.
- Security: webhook signatures checked, prompt-injection defences with tests, PR code never
  executed, the bot comments only (never approves or blocks).

## Results

<!-- results:start -->
_Benchmark in progress: 65/160 reviews done (80 cases x 2 variants). Numbers appear here automatically when it is final._
<!-- results:end -->

**What the numbers mean.** 40 real bugs from open-source Python projects (indexed by
[BugsInPy](https://github.com/soarsmu/BugsInPy), rebuilt from upstream git history), each
shown to the reviewer as the change that *introduced* the bug, plus 40 bug-free changes
from the same projects. A bug is **caught** when a comment lands within ±3 lines of the real
fix **and** an LLM judge from a different model family agrees that it describes the real
bug. The judge itself is checked against human labels. Every comment on a bug-free change
counts as a **false alarm**. Precision is strict: comments on bug PRs that don't match *the*
known bug count against it. Detection carries a 95% Wilson interval because n = 40. Full
definitions: [`src/reviewbot/bench/scoring.py`](src/reviewbot/bench/scoring.py) and
[DECISIONS D11–D12](DECISIONS.md).

**Ablations.** *Multi-stage vs single prompt*: same model, same diffs; the baseline
asks one prompt for all four categories. *Confidence filter*: a threshold sweep re-filtered
offline from the same saved findings (the model's confidence turned out to be uncalibrated,
so a simple on/off comparison would have shown nothing).

## How it works

```mermaid
flowchart LR
    GH[GitHub PR event] -->|webhook, HMAC checked| S[FastAPI server<br/>202 + queue]
    GA[GitHub Action] --> R
    S --> R[review_pull_request]
    R --> F[Fetch PR, diff,<br/>file context]
    F --> P1[1. Plan<br/>chunk, never truncate]
    P1 --> P2[2. Guard<br/>injection tripwire]
    P2 --> P3[3. Understand<br/>intent summary]
    P3 --> P4[4. Specialists<br/>security · errors · tests · correctness]
    P4 --> P5[5. Aggregate<br/>verify line, dedupe,<br/>threshold, cap]
    P5 --> P6[6. Post<br/>one review: summary + inline]
    P4 -.->|every call| L[LLM client<br/>budget · pacer · retry · re-ask]
```

| Stage | Code | What it guarantees |
|---|---|---|
| Plan | [`diff/chunk.py`](src/reviewbot/diff/chunk.py) | Every added line lands in some unit; skipped files are listed with a reason |
| Guard | [`pipeline/injection.py`](src/reviewbot/pipeline/injection.py) | Injection text yields a security finding even if the model is fooled |
| Understand | [`prompts/understand.py`](src/reviewbot/prompts/understand.py) | Failure is not fatal; specialists run without it |
| Specialists | [`prompts/specialists.py`](src/reviewbot/prompts/specialists.py) | One focused prompt per category, strict JSON schema |
| Aggregate | [`pipeline/aggregate.py`](src/reviewbot/pipeline/aggregate.py) | No comment on a line outside the diff, one comment per line |
| Post | [`github/review_pr.py`](src/reviewbot/github/review_pr.py) | Once per commit (hidden marker); incomplete reviews say so first |

Orchestration is [`pipeline/runner.py`](src/reviewbot/pipeline/runner.py): reading it top to
bottom *is* the control flow. Every failure mode and its test is in
[docs/FAILURE_HANDLING.md](docs/FAILURE_HANDLING.md).

## Quick start

```powershell
uv sync
copy .env.example .env    # then fill in GROQ_API_KEY (and GITHUB_TOKEN for PRs)
uv run reviewbot review examples/search_users.diff --dry-run   # plan + worst-case cost, no LLM
uv run reviewbot review demo/demo.diff --out runs/demo.json    # real review of the demo PR
uv run reviewbot pr --repo owner/name --number 1 --no-post     # review a GitHub PR, don't post
uv run pytest -q
```

Deploying as an Action or an App: [docs/DEPLOY.md](docs/DEPLOY.md).

## Reproducing the benchmark

```powershell
uv run python -I benchmark/build_dataset.py        # clone upstream repos, rebuild the 80 cases
uv run python -I benchmark/run_until_done.py       # review every case with both variants (resumable)
uv run python -I benchmark/evaluate.py             # judge + metrics -> benchmark/results/
uv run python -I benchmark/judge_validation.py score   # judge vs human labels
uv run python -I scripts/publish_results.py        # copy the numbers into this README + site
```

To recompute metrics from the committed raw results **without any LLM calls**, run
`benchmark/evaluate.py --no-judge`; judge verdicts are cached in
`benchmark/results/judgments.jsonl`. Every LLM call is priced from
[`config/pricing.toml`](config/pricing.toml) and logged to `runs/ledger.jsonl`. A run refuses
to start if it could exceed its cap.

## Cost

Reviewer: Groq `openai/gpt-oss-120b`. Judge: Gemini `gemini-3.5-flash-lite`. The whole
project, benchmark included, runs under a hard ₹500 cap enforced by the ledger. The
per-review cost in the results table is measured, not estimated.

## Limitations

- Benchmark bugs are small single-file fixes, so real-world detection is likely lower.
- Public open-source bugs may be in the model's training data.
- LLM confidence is uncalibrated, so the threshold is a blunt instrument.
- "Clean" changes are selected by heuristics (checked by hand on a sample) and may hide bugs.
- Render free sleeps when idle; the first review after a quiet period waits for the
  redelivery sweeper (up to ~30 min).

## Docs

- [DECISIONS.md](DECISIONS.md): every technical choice, with options and trade-offs
- [docs/FAILURE_ANALYSIS.md](docs/FAILURE_ANALYSIS.md): why the reviewer misses bugs, with concrete cases
- [docs/FAILURE_HANDLING.md](docs/FAILURE_HANDLING.md): failure modes → behaviour → test
- [docs/WHAT_BROKE.md](docs/WHAT_BROKE.md): real problems hit while building this
- [docs/DEPLOY.md](docs/DEPLOY.md): Action and App setup
- [docs/PLAN.md](docs/PLAN.md): the original plan
