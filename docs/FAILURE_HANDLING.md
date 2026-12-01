# Failure handling

The promise: **ReviewBot never presents an incomplete review as complete.** Whatever fails is
retried if that can help, and otherwise listed by name (stage, unit, files, category, reason)
in `coverage.failures`, with `coverage.complete = false`. The CLI exits with code 1 and prints
a `NOT REVIEWED:` line for each.

| # | Failure mode | Detected by | What happens | Test |
|---|---|---|---|---|
| 1 | Rate limit (HTTP 429) | status code | Pacer keeps us under tokens/requests per minute *before* sending; if a 429 still happens, retry after the server's `Retry-After` / "try again in 6.2s" | `test_pacing`, `test_structured::test_rate_limit_is_retried` |
| 2 | Quota exhausted for hours (e.g. daily cap) | server asks to wait > `max_delay` (60 s) | Don't wait; fail that pass now and report it | `test_retry::test_long_server_wait_is_not_waited_out` |
| 3 | Server error (5xx), network error | status / exception type | Retry with exponential backoff + jitter, up to 4 attempts | `test_retry`, `test_structured` |
| 4 | Bad request (4xx other than 408/409/429) | status code | Not retried (would fail identically); pass reported as failed | `test_structured::test_bad_request_is_not_retried` |
| 5 | Provider hangs | per-attempt timeout (90 s) | Treated as retryable | `test_structured::test_slow_call_times_out_and_is_retried` |
| 6 | Model returns invalid JSON / wrong fields | Pydantic validation | Re-ask once with the exact validation error attached; if still invalid, pass reported as failed | `test_structured::test_reask_*`, `test_pipeline::test_invalid_json_*` |
| 7 | Output cut off at the token limit | `finish_reason` = length | Re-ask asking for at most 5 shorter findings | `test_structured::test_cut_off_output_*` |
| 8 | Finding on a line that isn't in the diff (hallucination) | location check in aggregate | Dropped, kept in `dropped` with reason `invalid_location` | `test_aggregate`, `test_pipeline` |
| 9 | Summary ("understand") stage fails | exception | Specialists run without the summary; failure listed | `test_pipeline::test_understand_failure_is_not_fatal` |
| 10 | One specialist pass fails | exception | Other passes continue; that unit+category listed as not reviewed; stage = `partial` | `test_pipeline::test_failed_pass_*` |
| 11 | Run budget would be exceeded | worst-case reservation before each call | Call refused before spending; remaining passes listed; `budget_warning` logged | `test_budget`, `test_pipeline::test_budget_cap_*` |
| 12 | Project budget (₹500) used up | ledger total at start | Run refused before any call | `test_budget::test_ledger_limits_total_budget` |
| 13 | Price unknown for a model | pricing lookup | Run refused (costs are never guessed) | `test_budget::test_unknown_model_refuses` |
| 14 | Diff too big | `max_units` guard (40 units) | First 40 units reviewed; every other unit listed as not reviewed | `test_huge_diff::test_unit_limit_*` |
| 15 | Run takes too long | run deadline (15 min) | Passes not started (or cut off) by the deadline are listed | `test_huge_diff::test_run_deadline_*` |
| 16 | Huge single hunk | chunker | Split into overlapping windows; every line reviewed | `test_chunk`, `test_huge_diff::test_every_added_line_*` |
| 17 | Binary / deleted / rename-only file | parser + chunker | Listed in `skipped_files` with reason | `test_chunk::test_skipped_files_*` |
| 18 | Prompt injection in diff or PR text | regex detector (no LLM) | Security finding with confidence 1.0 + `injection_suspected` flag, even if the model is fooled | `test_injection::test_compromised_model_*` |
| 19 | Fake data-block end marker in diff | marker escaping + random nonce | Attacker text can't close the untrusted block | `test_injection::test_fake_end_marker_*` |
| 20 | Model output forges our marker / pings users | output sanitizer | `<!--` escaped, `@mentions` broken, length capped | `test_injection::test_model_output_*` |
| 21 | Forged webhook | HMAC-SHA256 signature, constant-time compare | Rejected with 401 before anything is parsed or queued | `test_webhook`, `test_server::test_forged_signature_is_rejected` |
| 22 | Same webhook delivered twice | delivery-ID dedupe + hidden marker on posted review | Second one ignored; marker checked before the review *and* again right before posting (a redelivery may have finished meanwhile) | `test_webhook`, `test_server::test_duplicate_*`, `test_github::test_same_commit_*` |
| 23 | Secret about to be committed | pre-commit hook | Commit blocked; location printed, secret never printed | `test_secrets_scan` (+ manual check, see WHAT_BROKE) |
| 24 | Crash midway through a run | `finally` in CLI | Money already spent is still written to the ledger | — |
| 25 | Server asleep / slow, GitHub's 10 s webhook timeout | GitHub marks the delivery failed | /webhook only validates and queues (202 in ms); a scheduled workflow redelivers failed deliveries every 30 min | `test_server::test_redelivery_*` |
| 26 | Burst of PRs | bounded queue (20) | 503 so the delivery is marked failed and redelivered later, instead of unbounded memory use | — |
| 27 | One job crashes | `try/except` around each job | Logged and listed in `/status`; the worker keeps serving the next job | `test_server::test_crashing_job_*` |
| 28 | GitHub won't render a huge diff (406) | status code | Rebuild the diff from per-file patches; files with no patch are listed as not reviewed and the review is marked incomplete | `test_github::test_too_large_diff_*` |
| 29 | GitHub rejects an inline comment position (422) | status code | Re-post with every finding written out in the summary: nothing lost | `test_github::test_rejected_inline_*` |
| 30 | Stranger installs the public App | owner allow-list, fail closed | Ignored (202, no work); an empty allow-list reviews nothing | `test_server::test_stranger_*`, `test_empty_allow_list_*` |
| 31 | Budget used up when a PR arrives | ledger check before any LLM call | Refused and logged; nothing posted | `test_github::test_exhausted_budget_*` |
| 32 | Incomplete review in CI | coverage flag | Review posted with "Incomplete" first, and the Action step exits 1 (not a silent green) | `test_github::test_summary_marks_incomplete_*` |
| 33 | API key missing (e.g. Action secret not added) | empty env var = unset; client built first | Refused before any GitHub or LLM call; nothing posted; exit 2 | `test_github::test_missing_api_key_*` |
| 34 | Incomplete review already posted for a commit | marker `status=partial` | A later run reviews the commit again instead of skipping it | `test_webhook::test_only_complete_*`, `test_github::test_incomplete_review_*` |
| 35 | Provider error text in a public comment (account IDs, long JSON) | `public_error` in formatting | Summary shows a short reason ("daily limit reached; re-run later"); full error only in logs/JSON | `test_github::test_provider_errors_*` |

## What we deliberately don't handle yet
- **Code from the PR is never executed.** ReviewBot only reads diffs as text; there is no
  sandbox because nothing runs.
- The in-memory delivery dedupe and job queue are lost on restart; the review marker (row 22)
  and the redelivery sweeper (row 25) cover that.
- On Render's free plan the ledger file is wiped on redeploy, so the deployed bot's spend
  record is per deploy. It runs on Groq's free tier, which cannot bill, so this is accepted.
- The injection detector is a tripwire, not a full filter: a rephrased injection can slip
  past it. The model's own resistance and the fact that the model has no tools are the
  other layers.
