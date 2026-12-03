from reviewbot.bench.dataset import BenchCase
from reviewbot.bench.scoring import finding_key, near_truth, score_case, summarize, wilson
from reviewbot.models import Category, Finding, Severity

BUG = BenchCase(id="bug-x-1", kind="bug", project="x", repo_url="u", base_sha="a",
                head_sha="b", file="m.py", changed_lines=2, truth_lines=[20])
CLEAN = BUG.model_copy(update={"id": "clean-x-1", "kind": "clean", "truth_lines": []})


def mk(line: int, file: str = "m.py", title: str = "t") -> Finding:
    return Finding(id=str(line), unit_id="u1", category=Category.CORRECTNESS, file=file,
                   line=line, severity=Severity.HIGH, title=title, explanation="e",
                   suggested_fix="f", confidence=0.9)


def test_near_truth_window() -> None:
    assert near_truth(mk(17), BUG) and near_truth(mk(23), BUG)
    assert not near_truth(mk(16), BUG) and not near_truth(mk(24), BUG)
    assert not near_truth(mk(20, file="other.py"), BUG)


def outcome(case, findings, verdicts):  # type: ignore[no-untyped-def]
    return score_case(case, findings, verdicts, complete=True, cost_inr=0.1, duration_s=2,
                      pacing_wait_s=1)


def test_caught_needs_location_and_judge() -> None:
    near, far = mk(21, title="real"), mk(50)
    yes = {finding_key(BUG.id, near): True}
    assert outcome(BUG, [near, far], yes).caught
    assert outcome(BUG, [near], {}).located and not outcome(BUG, [near], {}).caught
    assert not outcome(BUG, [far], {finding_key(BUG.id, far): True}).caught  # too far


def test_summary_metrics() -> None:
    near = mk(21)
    outs = [outcome(BUG, [near, mk(50)], {finding_key(BUG.id, near): True}),
            outcome(CLEAN, [mk(5), mk(9)], {}), outcome(CLEAN, [], {})]
    s = summarize(outs)
    assert s["bugs_caught"] == 1 and s["detection_rate"] == 1.0
    assert s["false_alarms_per_clean_pr"] == 1.0
    assert s["clean_prs_with_zero_findings"] == 1
    assert s["precision"] == 0.25  # 1 matched of 4 findings
    assert s["latency_s_excl_rate_limit_wait"] == 1.0


def test_wilson_interval() -> None:
    lo, hi = wilson(20, 40)
    assert 0.34 < lo < 0.36 and 0.64 < hi < 0.66


def test_cohen_kappa() -> None:
    import importlib.util
    from pathlib import Path

    path = Path(__file__).parents[1] / "benchmark" / "judge_validation.py"
    spec = importlib.util.spec_from_file_location("jv", path)
    assert spec and spec.loader
    jv = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(jv)
    same = [True, False, True, False]
    assert jv.cohen_kappa(same, same) == 1.0
    # Agreement no better than chance -> kappa 0.
    assert abs(jv.cohen_kappa([True, True, False, False], [True, False, True, False])) < 1e-9


def test_sheet_never_overwrites_filled_labels(tmp_path, monkeypatch) -> None:
    import importlib.util
    import json
    from pathlib import Path

    path = Path(__file__).parents[1] / "benchmark" / "judge_validation.py"
    spec = importlib.util.spec_from_file_location("jv", path)
    assert spec and spec.loader
    jv = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(jv)

    results = tmp_path / "results"
    results.mkdir()
    (results / "judgments.jsonl").write_text(json.dumps({"key": "k", "matches": True}) + "\n",
                                             encoding="utf-8")
    labels = tmp_path / "judge_labels.csv"
    filled = "item,key,case_id,label\n1,k,bug-x,yes\n"
    labels.write_text(filled, encoding="utf-8")
    sheet = tmp_path / "SHEET.md"
    monkeypatch.setattr(jv, "RESULTS", results)
    monkeypatch.setattr(jv, "LABELS", labels)
    monkeypatch.setattr(jv, "SHEET", sheet)
    monkeypatch.setattr(jv, "DATA", tmp_path / "missing")  # sheet would fail if it got that far
    monkeypatch.setattr(jv, "ROOT", tmp_path)

    jv.make_sheet()

    assert labels.read_text(encoding="utf-8") == filled
    assert not sheet.exists()
