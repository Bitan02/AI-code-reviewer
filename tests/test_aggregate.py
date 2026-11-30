from reviewbot.models import Category, Finding, Severity
from reviewbot.pipeline.aggregate import aggregate

COMMENTABLE = {"app/users.py": set(range(14, 34))}


def mk(line: int, *, cat: Category = Category.CORRECTNESS, conf: float = 0.9,
       sev: Severity = Severity.HIGH, file: str = "app/users.py",
       title: str = "bug", explanation: str = "something breaks") -> Finding:
    return Finding(id=f"{line}-{cat.value}-{conf}", unit_id="u1", category=cat, file=file,
                   line=line, severity=sev, title=title, explanation=explanation,
                   suggested_fix="fix it", confidence=conf)


def test_invalid_locations_are_dropped() -> None:
    kept, dropped = aggregate(
        [mk(22), mk(99), mk(22, file="other.py"), mk(30, file="b/app/users.py")],
        COMMENTABLE, threshold=0.0, max_comments=10)
    assert [(f.file, f.line) for f in kept] == [("app/users.py", 22), ("app/users.py", 30)]
    assert sorted(d.finding.line for d in dropped if d.reason == "invalid_location") == [22, 99]


def test_duplicates_keep_most_confident() -> None:
    kept, dropped = aggregate([mk(22, conf=0.7), mk(23, conf=0.95)], COMMENTABLE,
                              threshold=0.0, max_comments=10)
    assert [f.confidence for f in kept] == [0.95]
    assert [d.reason for d in dropped] == ["duplicate"]


def test_same_line_across_categories_is_one_comment() -> None:
    a = mk(22, cat=Category.SECURITY, title="SQL injection",
           explanation="user input formatted into SQL query", conf=0.95)
    b = mk(22, cat=Category.TEST_COVERAGE, title="Potential injection in search",
           explanation="no test covers malicious names", conf=0.9)
    kept, dropped = aggregate([a, b], COMMENTABLE, threshold=0.0, max_comments=10)
    assert [f.category for f in kept] == [Category.SECURITY]
    assert [d.reason for d in dropped] == ["duplicate"]


def test_nearby_lines_different_categories_kept_unless_similar() -> None:
    a = mk(21, cat=Category.ERROR_HANDLING, title="Connection never closed",
           explanation="the sqlite connection leaks on every call")
    b = mk(22, cat=Category.SECURITY, title="SQL injection",
           explanation="user input formatted into SQL query")
    c = mk(23, cat=Category.CORRECTNESS, title="SQL injection",
           explanation="user input formatted into SQL query string", conf=0.5)
    kept, dropped = aggregate([a, b, c], COMMENTABLE, threshold=0.0, max_comments=10)
    assert sorted(f.line for f in kept) == [21, 22]
    assert [d.finding.line for d in dropped] == [23]


def test_threshold_and_cap() -> None:
    findings = [mk(15, conf=0.3), mk(18, sev=Severity.LOW), mk(25, sev=Severity.CRITICAL),
                mk(30, sev=Severity.MEDIUM)]
    kept, dropped = aggregate(findings, COMMENTABLE, threshold=0.6, max_comments=2)
    assert sorted(f.line for f in kept) == [25, 30]  # most severe two
    reasons = {d.finding.line: d.reason for d in dropped}
    assert reasons == {15: "low_confidence", 18: "over_cap"}


def test_no_filter_ablation_keeps_low_confidence() -> None:
    kept, _ = aggregate([mk(15, conf=0.1)], COMMENTABLE, threshold=0.0, max_comments=10)
    assert len(kept) == 1
