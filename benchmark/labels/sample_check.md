# Human sample check of the benchmark dataset

| Date | Dataset version | Sample | Result |
|---|---|---|---|
| 2026-12-01 | first build (`c49f181`) | 10 cases, seed 7 | Pre-check by Claude found 4/5 clean cases trivial or flawed and one over-broad truth → filters fixed, dataset rebuilt |
| 2026-12-01 | rebuild (`142da4b`) | 10 cases, seed 7: bug-tqdm-8, bug-thefuck-22, bug-thefuck-15, bug-tqdm-4, bug-matplotlib-17, clean-youtube-dl-aaf9d904aa, clean-fastapi-6c7da43e51, clean-fastapi-e9f2a3c291, clean-matplotlib-98a949ee78, clean-tqdm-b30b1b75a4 | **Approved by the project owner: all 10 OK** |

Regenerate the sheet with `uv run python -I benchmark/make_review_sheet.py`.
