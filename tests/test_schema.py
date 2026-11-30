import json

from reviewbot.llm.schema import llm_schema
from reviewbot.models import IntentSummary, SpecialistResponse


def test_schema_is_flat_closed_and_fully_required() -> None:
    s = llm_schema(SpecialistResponse)
    text = json.dumps(s)
    assert "$ref" not in text and "$defs" not in text and "minimum" not in text
    item = s["properties"]["findings"]["items"]
    assert item["additionalProperties"] is False
    assert set(item["required"]) == set(item["properties"])
    assert item["properties"]["severity"]["enum"] == ["critical", "high", "medium", "low"]


def test_field_named_like_a_keyword_survives() -> None:
    # Regression: the cleaner used to drop every "title" key, including our `title` field,
    # so the model never produced it and every response failed validation.
    item = llm_schema(SpecialistResponse)["properties"]["findings"]["items"]
    assert set(item["properties"]) == {
        "file", "line", "severity", "title", "explanation", "suggested_fix", "confidence"}
    assert "title" not in item["properties"]["file"]  # the keyword is still removed
    assert set(item["required"]) == set(item["properties"])


def test_intent_schema() -> None:
    s = llm_schema(IntentSummary)
    assert s["required"] == ["summary", "change_type", "risky_areas"]
