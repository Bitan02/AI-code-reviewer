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
