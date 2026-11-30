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


def test_intent_schema() -> None:
    s = llm_schema(IntentSummary)
    assert s["required"] == ["summary", "change_type", "risky_areas"]
