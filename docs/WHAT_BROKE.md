# What broke and how I fixed it

Real notes, added as they happen. Format: date — symptom — root cause — fix.

- **2026-12-01 — Plan built on stale facts.** The first plan (written from memory) picked
  Gemini 2.5 Flash and Hugging Face Docker Spaces. A live check showed 2.5 Flash was
  deprecated and auto-rerouted to another model that same day, and Docker Spaces now need a
  paid plan. BugsInPy also turned out to have no license file. **Fix:** switched to Groq
  gpt-oss-120b + Render, use BugsInPy only as an index of commit SHAs, and moved all prices
  into `config/pricing.toml` with source and check date. **Lesson:** verify vendor facts
  before designing around them, and pin model IDs.

- **2026-12-01 — API keys pasted into `.env.example`.** That file is tracked by git, so the
  next commit would have published both keys. Caught before any commit. **Fix:** moved them
  to the git-ignored `.env` and blanked the example. **Lesson:** `.gitignore` protects `.env`
  only; a pre-commit secret scanner (planned for phase 3) protects every file.

- **2026-12-01 — `reviewbot` command: "No module named reviewbot".** `uv sync` ran before
  `src/reviewbot/` had any files, so the installed package was empty. **Fix:**
  `uv sync --reinstall-package reviewbot`.

- **2026-12-01 — CLI crashed printing "₹" on Windows.** `UnicodeEncodeError: 'charmap'` —
  the Windows console defaults to cp1252, which has no rupee sign. **Fix:** the CLI switches
  stdout/stderr to UTF-8 with `errors="replace"` at startup. Same fix also protects us from
  non-ASCII code in diffs.

- **2026-12-01 — Every specialist answer failed validation: "title: Field required".**
  The schema cleaner removed the JSON-Schema keyword `title` everywhere, including inside
  `properties`, where `title` is one of *our field names*. The model never saw the field.
  The unit test missed it because it only checked `required == properties`, which stayed
  consistent (both were missing `title`). **Fix:** never filter keys inside `properties`;
  regression test now checks the exact expected field names. **Lesson:** test against the
  expected values, not just internal consistency. Pydantic validation is what caught it:
  without it we would have shipped findings with no title.

- **2026-12-01 — Groq HTTP 429 on the 4th call of a review.** First live run. The message
  settles what the docs disagreed on: free tier = **8,000 tokens per minute** for
  gpt-oss-120b, and one review of a small diff uses ~6.5K tokens. Even sequential calls hit
  it. The run did *not* crash: it reported `INCOMPLETE` and named the unreviewed pass, which
  is the intended behaviour. **Fix (phase 3):** retry-after-aware backoff and a
  tokens-per-minute pacer.

- **2026-12-01 — Secret scanner flagged an empty `GITHUB_TOKEN=` as a secret.** In the
  env-file pattern, `\s*` after `=` also matches a newline, so the *next* line
  (`GITHUB_APP_ID=`) was read as the value. **Fix:** `[ \t]*` instead of `\s*`; regression
  test with empty values. **Lesson:** `\s` includes `\n` — easy to forget in multiline regex.

- **2026-12-01 — Groq's "try again in 6.2475s." was not understood.** Unit test caught it:
  the regex `[0-9hms.]+` swallowed the sentence's final period, so parsing failed and we'd
  have ignored the server's wait time. Groq can also say "860ms", which the first parser
  would have read as minutes. **Fix:** parse explicit `<number><unit>` pieces, with `ms`
  tried before `m`.

- **2026-12-01 — Before/after for rate limiting (live, same diff, same model).** Phase 2:
  `INCOMPLETE`, 3/4 passes, one 429. Phase 3: `COMPLETE`, 4/4 passes, 0 retries; the pacer
  spent 59 s waiting so no request was ever rejected. One small review now takes ~60 s on
  Groq's free tier: the cost of the 8K tokens/minute limit.

- **Open issue (not fixed yet) — duplicate findings across specialists.** Live runs show the
  same bug reported by 2–3 specialists in different words (e.g. SQL injection at line 22 by
  security, correctness *and* test-coverage). Word-overlap dedupe misses them because the
  titles differ. Root cause is category drift (the test-coverage pass reports bugs instead
  of missing tests). To be fixed and *measured* on the benchmark, not tuned on 2 examples.

- **2026-12-01 — Dataset build crashed: `KeyError: 'fixed_commit_id'`.** All 43 youtube-dl
  entries in the BugsInPy index are written `fixed_commit_id ="..."` (space before `=`,
  CRLF line endings), unlike every other project. **Fix:** parser tolerates whitespace
  around `=`; entries still missing an ID are logged and skipped instead of crashing the
  whole build. **Lesson:** "established dataset" doesn't mean "uniform format" — validate
  inputs per record.

- **2026-12-01 — No clean partner for `bug-cookiecutter-1`.** cookiecutter is small; none of
  the ~300 earlier commits passed every clean filter. Kept 40 bugs / 39 clean rather than
  loosening a filter for one case. False-alarm rate is reported *per clean PR*, so the
  denominators stay honest.

- **2026-12-01 — First sample check: 4 of 5 "clean" diffs were too easy or hidden fixes.**
  Found by reading the 10-sample sheet before handing it over. One docstring-only change
  (my regex treated `#` comments but not docstring text as non-code), two `__version__`
  release bumps, and one commit whose message said "so it won't break when there is space"
  — a fix my keyword list missed. On the bug side, one fix also re-indented a string, so
  whitespace-only lines counted as "truth". **Fix:** compare Python syntax trees with
  docstrings removed (comments never reach the AST); reject release/version-bump commits;
  more fix words (break, prevent, handle, properly, closes #N, …); truth lines computed from
  a whitespace-insensitive diff (`git diff -w`). Each failure is now a regression test.
  **Lesson:** a heuristic filter is a hypothesis; read real samples before trusting it.

- **2026-12-01 — Correction to my own reasoning on "hidden fixes".** After the rebuild, two
  clean samples still read like small fixes. On reflection that is *not* a defect: a clean
  case only has to not *introduce* a bug, and a correct fix doesn't. What actually broke the
  first sample was trivial changes (version bumps, docstring-only), which make false alarms
  artificially easy to avoid. The wider fix-word list stays as a cheap conservative filter,
  but I stopped tuning on message wording. Remaining known quirk: truth lines can include a
  purely cosmetic change that isn't whitespace (e.g. `'...'` → `"..."` in thefuck-15);
  scoring uses ±3 lines, so the effect is small, and it's listed as a limitation.

- **2026-12-01 — Benchmark run interrupted: network dropped (computer slept).** After 29
  multi-stage cases, calls failed with `getaddrinfo failed` (DNS) and `ConnectTimeout`.
  Retries ran out within seconds, the affected cases were saved as `INCOMPLETE` with the
  exact error, and nothing was charged for calls that never reached the provider. The
  session itself ended with the run. **Fix:** none needed in the code: resumed with
  `--retry-incomplete`, which skips the 27 complete cases (no double spending) and re-runs
  only the incomplete ones. Asked the app to keep the machine awake for long runs.
  **Lesson:** resumability is what made a crash an inconvenience instead of a re-spend.

- **2026-12-01 — Dry-running the evaluation on partial results exposed three problems.**
  1. *Latency of -620 s:* the benchmark shares one pacer across cases, and each result
     stored the pacer's running total of rate-limit waiting. **Fix:** each run records only
     its own wait (regression test); the 42 already-saved results were corrected by
     `benchmark/fix_pacing_wait.py` (running total → per-case difference, in file-write
     order; original kept as `pacing_wait_s_cumulative_raw`).
  2. *Confidence filter does nothing:* all 95 raw findings had confidence 0.7–1.0, so a 0.6
     threshold never removes anything and an on/off ablation would be meaningless.
     **Change:** report a threshold sweep (0 / 0.6 / 0.8 / 0.9 / 1.0) computed offline from
     the same raw findings. Finding in itself: LLM self-reported confidence is uncalibrated.
  3. *"Located within ±3 lines" is nearly trivial here:* median bug diff has only 7
     commentable lines, and 79 of 94 findings sat exactly on a truth line. **Change:** also
     report exact-line hits; the judge's verdict is what "caught" really rests on.
  Plus the "₹" console crash again in a new script → moved the UTF-8 fix to a shared helper.

- **2026-12-01 — Groq free tier daily cap stopped the benchmark half way.** ~200K tokens per
  rolling 24 h; a multi-stage review uses ~7.3K tokens. The runner stopped cleanly (exit 4)
  without saving the interrupted case; 40/80 multi-stage cases done.

- **2026-12-01 — The background benchmark loop died with the editor session.** The loop had
  been started from the assistant's session; when that session restarted, the process was
  killed. It was restarted from a normal terminal. **Lesson:** day-long jobs belong in a
  terminal you own; resumability (all progress on disk) made it a non-event.

- **2026-12-01 — Building phase 6 while the benchmark was still running.** The package is
  installed in editable mode, so any change to the pipeline would silently change the
  reviewer for the remaining benchmark cases and mix two versions in one result table.
  **Rule followed:** phase 6/7 only added new modules (GitHub client, server, formatting);
  the pipeline modules got docstring edits only.

- **2026-12-01 — "Publish only final numbers" vs CI.** The first version of
  `publish_results.py` showed progress from `summary.json`, which is regenerated locally
  from partial data and not committed, so CI's `--check` would disagree with the README.
  **Fix:** progress is counted from the committed raw result files instead.

- **2026-12-01 — The demo app failed our own lint.** The demo PR is *supposed* to contain
  bad code, and its tests import a package that only exists in the generated demo repo.
  **Fix:** `demo/base` and `demo/pr` are excluded from ruff; they are content, not code.

- **2026-12-01 — First live run on the demo PR: two real bugs.** The demo repo had no
  `GROQ_API_KEY` secret yet, so the Action passed an *empty string* as the key.
  1. `Settings` treated `""` as a key; the HTTP client rejected the empty `Bearer` header,
     which was classified as a network error and retried for ~2 minutes before posting an
     empty "Incomplete review". **Fix:** empty secrets count as unset, and the PR review
     refuses before any GitHub or LLM call when the model client can't be built
     (regression test).
  2. That incomplete review carried the idempotency marker, so after adding the key a
     re-run would have skipped the commit as "already reviewed". **Fix:** marker v2 records
     `status=complete|partial`; only complete reviews block a retry, and v1 markers are
     ignored (tests). This is exactly the kind of bug unit tests with a fake LLM missed:
     they never exercised "configuration missing in CI".

- **2026-12-02 — The judge graded comments as "backwards" that were right.** Reading the
  multi-stage misses for the failure analysis, almost every judge rejection said the
  reviewer "describes the change in reverse". Cause: the judge prompt showed the developer's
  fix (buggy → fixed) but never said the reviewer saw the *bug-introducing* PR, the fix
  reversed. So a correct comment like "this PR removes the WebSocket route block, which
  breaks nested routes" (bug-fastapi-15) contradicted a fix that *adds* that block.
  **Fix:** judge prompt v2 states the direction explicitly; the human labelling sheet says
  the same; every candidate was re-judged (₹2.22). v1 verdicts are kept in
  `benchmark/results/judgments_v1.jsonl` and `benchmark/compare_judges.py` publishes the
  difference (`judge_v1_vs_v2.json`): flips went only from "no" to "yes".
  **Why this is not grade-shopping:** the change fixes missing *context* (a factual error
  about the setup), not the grading criteria, which are unchanged; both versions are
  published; and the 20 validation labels are scored against both judges. (Those labels
  ended up written by an AI model, Claude Opus 5.5, not a human; see the next entry.) **Lesson:** read the judge's *reasons*, not
  just its verdicts, before trusting a number. Even v2 still gets the direction wrong once
  (bug-luigi-25, see docs/FAILURE_ANALYSIS.md).

- **2026-12-02 — Finished the benchmark on the Gemini fallback reviewer.** The Groq free
  tier's daily token cap kept stopping the run (multi 63/80, single 2/80 done after two
  days of 30-minute retry rounds). Decision: run the remaining 94 reviews on
  `gemini:gemini-3.5-flash-lite` (`run.py --model`), with the prompts and pipeline
  unchanged. Final mix: multi = 63 Groq + 17 Gemini (the 17 are all clean cases);
  single = 2 Groq + 78 Gemini. **What this costs the results:** (1) the multi vs single
  table now compares architectures *and* models (mostly gpt-oss-120b vs mostly Flash-Lite),
  so it is not the clean "same model" ablation planned in D12; (2) the judge is the same
  model as the reviewer for the Gemini-reviewed bug cases, which brings back the
  self-preference risk the different-family judge was chosen to avoid. Multi-stage
  detection is unaffected (all 40 bug cases were reviewed by Groq). `evaluate.py` and
  `publish_results.py` now print the reviewer-model mix next to the numbers. **To get a
  clean ablation:** re-run `single` on Groq (`run.py --variant single --model
  groq:openai/gpt-oss-120b` after moving the Gemini results aside), about two free-tier days.

## The judge's check ended up model-vs-model, not human-vs-model

- **What happened:** the plan was 20 human labels. The author asked the coding assistant
  (Claude Opus 5.5) to write them instead. A first attempt also found the label file empty
  after labelling: `run_until_done.py` regenerates the sheet on every run and
  `judge_validation.py sheet` overwrote the CSV unconditionally, so filled-in labels could be
  wiped silently.
- **Fix:** `sheet` refuses to overwrite a CSV that has any label (tested). `score` requires
  `--labeler` (and `--ai-labeler` for a model) and writes both into
  `judge_validation.json`, and `publish_results.py` prints who labelled, so the README can't
  call model labels "human".
- **Result** (`benchmark/results/judge_validation.json`): the v2 judge agrees with the
  labels on 17/20. On the 14 items both judges saw, v1 agrees on 13 and v2 on 12; the one
  difference is `bug-spacy-10`, where v2 says "match" and the labels say no. One item out
  of 14 is noise, so this neither supports nor undermines the v2 change; the case for v2
  rests on the direction error found in its reasons.
- **Lesson:** a judge checked by another model inherits the shared blind spots of LLMs.
  Twenty labels by a person remain the open item.

