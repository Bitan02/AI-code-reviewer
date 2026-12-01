# Planted bugs in the demo PR (answer key)

The demo PR (`add-discounts` branch, built by `make_demo_repo.py`) adds order search and
discount codes to `shop/orders.py`. It contains these deliberate problems. Line numbers are
in the new `shop/orders.py`.

| # | Line | Category | Problem |
|---|---|---|---|
| 1 | 43 | security | SQL injection: `customer` is put into the SQL string with an f-string. |
| 2 | 52 | correctness | Expiry check is inverted: valid codes are ignored, expired codes are applied. |
| 3 | 54 | correctness | Returns the *discount amount* instead of the price after the discount. |
| 4 | 55–56 | error handling | `except Exception: pass` hides every error, not just an unknown code. |
| 5 | 41, 48 | test coverage | Two new public functions, no tests. |

This file is the answer key for a human looking at the demo. It is not part of the
benchmark: the benchmark uses only real historical bugs (see `benchmark/`).
