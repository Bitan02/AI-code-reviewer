"""Publishing numbers: partial benchmark results must never reach the README or the site."""

import sys
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).parents[1] / "scripts"))
import publish_results as pub  # noqa: E402

EV = pub._evaluate_module()


def variant(bugs: int, cleans: int) -> dict[str, Any]:
    return {"bug_cases": bugs, "clean_cases": cleans, "incomplete_cases": 0,
            "bugs_located": 3, "bugs_hit_exact_line": 2, "bugs_caught": 2,
            "detection_rate": 0.5, "detection_ci95": [0.1, 0.9],
            "false_alarms_per_clean_pr": 0.25, "clean_prs_with_zero_findings": 3,
            "total_findings": 8, "matched_findings": 2, "precision": 0.25,
            "cost_inr_per_review": 0.1, "latency_s_per_review": 9.0,
            "latency_s_excl_rate_limit_wait": 3.0}


def summary(bugs: int, cleans: int, unjudged: int = 0) -> dict[str, Any]:
    return {"variants": {f"{v}/{t}": variant(bugs, cleans)
                         for v in ("multi", "single") for t in EV.FILTERS},
            "unjudged_candidates": unjudged}


def test_partial_results_are_not_published() -> None:
    assert not pub.final_status(summary(4, 3), total=8)[0]
    assert not pub.final_status(summary(4, 4, unjudged=1), total=8)[0]
    block = pub.readme_block(EV, summary(4, 3), None, total=8)
    assert "in progress" in block and "%" not in block
    assert "Partial results are never shown" in pub.results_html(EV, summary(4, 3), None, 8)


def test_final_results_render_from_summary_only() -> None:
    s = summary(4, 4)
    jv = {"n": 20, "agreement": 0.85, "cohen_kappa": 0.7}
    block = pub.readme_block(EV, s, jv, total=8)
    assert "2/4 (50%, 95% CI 10%–90%)" in block and "85% agreement" in block
    page = pub.results_html(EV, s, jv, total=8)
    assert page.count("<table>") == 2 and "0.25" in page


def test_demo_findings_are_html_escaped() -> None:
    result = {"findings": [{"severity": "high", "category": "security", "file": "a.py",
                            "line": 3, "title": "<script>x</script>", "explanation": "e",
                            "suggested_fix": "f"}],
              "coverage": {"complete": True}, "usage": {"input_tokens": 1,
                                                        "output_tokens": 2},
              "cost_inr": 0.01, "model": "m"}
    out = pub.demo_html(result)
    assert "<script>" not in out and "&lt;script&gt;" in out


def test_readme_markers_required() -> None:
    try:
        pub.update_readme("no markers", "x")
    except SystemExit:
        return
    raise AssertionError("expected SystemExit")
