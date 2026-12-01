import pytest

from reviewbot.github.webhook import (
    DeliveryDeduper,
    already_reviewed,
    review_marker,
    sign,
    verify_signature,
)

BODY = b'{"action":"opened"}'


def test_valid_signature_accepted() -> None:
    assert verify_signature("s3cret", BODY, sign("s3cret", BODY))


@pytest.mark.parametrize("header", [None, "", "sha1=abc", sign("wrong", BODY),
                                    sign("s3cret", BODY + b" ")])
def test_bad_signatures_rejected(header: str | None) -> None:
    assert not verify_signature("s3cret", BODY, header)


def test_empty_secret_never_verifies() -> None:
    assert not verify_signature("", BODY, sign("", BODY))


def test_duplicate_delivery_ignored_and_expires() -> None:
    now = [0.0]
    d = DeliveryDeduper(ttl_s=100, clock=lambda: now[0])
    assert d.first_time("abc")
    assert not d.first_time("abc")
    now[0] = 101
    assert d.first_time("abc")


def test_deduper_is_bounded() -> None:
    d = DeliveryDeduper(max_items=3)
    for i in range(10):
        d.first_time(str(i))
    assert len(d._seen) <= 3


def test_review_marker_round_trip() -> None:
    sha = "0123456789abcdef0123456789abcdef01234567"
    body = f"## ReviewBot\nall good\n{review_marker(sha)}"
    assert already_reviewed(sha, ["other comment", body])
    assert not already_reviewed("fedcba9", [body])
    with pytest.raises(ValueError):
        review_marker("not-a-sha -->")


def test_only_complete_reviews_count() -> None:
    sha = "abcdef1"
    assert not already_reviewed(sha, [review_marker(sha, complete=False)])
    # v1 markers were posted even for incomplete runs, so they no longer count.
    assert not already_reviewed(sha, [f"<!-- reviewbot:v1 head_sha={sha} -->"])
