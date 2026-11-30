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
| 21 | Forged webhook | HMAC-SHA256 signature, constant-time compare | Rejected (wired up in phase 6) | `test_webhook` |
| 22 | Same webhook delivered twice | delivery-ID dedupe + hidden marker on posted review | Second one ignored; marker check survives restarts | `test_webhook` |
| 23 | Secret about to be committed | pre-commit hook | Commit blocked; location printed, secret never printed | `test_secrets_scan` (+ manual check, see WHAT_BROKE) |
| 24 | Crash midway through a run | `finally` in CLI | Money already spent is still written to the ledger | — |

## What we deliberately don't handle yet
- **Code from the PR is never executed.** ReviewBot only reads diffs as text; there is no
  sandbox because nothing runs.
- The in-memory delivery dedupe is lost on restart; the review marker (row 22) covers that.
- The injection detector is a tripwire, not a full filter: a rephrased injection can slip
  past it. The model's own resistance and the fact that the model has no tools are the
  other layers.
