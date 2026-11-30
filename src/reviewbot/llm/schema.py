"""Convert a Pydantic model into the JSON schema we send to the LLM provider.

Providers support only a subset of JSON Schema in "structured output" mode (Groq strict mode
requires every property to be required and additionalProperties=false, and neither provider
needs $ref indirection). So we:
- inline $refs,
- drop titles/defaults and numeric/length constraints (ranges stay in the field description),
- mark objects closed and all properties required.
The schema is a *guide* for the model. Pydantic validation on our side is the real contract,
so dropping e.g. `minimum` here loses no safety.
"""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel

_DROP = {"title", "default", "minimum", "maximum", "exclusiveMinimum", "exclusiveMaximum",
         "minLength", "maxLength", "minItems", "maxItems"}


def llm_schema(model: type[BaseModel]) -> dict[str, Any]:
    raw = model.model_json_schema()
    defs: dict[str, Any] = raw.pop("$defs", {})

    def walk(node: Any) -> Any:
        if isinstance(node, list):
            return [walk(x) for x in node]
        if not isinstance(node, dict):
            return node
        if "$ref" in node:
            return walk(defs[node["$ref"].split("/")[-1]])
        out = {k: walk(v) for k, v in node.items() if k not in _DROP}
        if out.get("type") == "object":
            out["additionalProperties"] = False
            out["required"] = list(out.get("properties", {}).keys())
        return out

    result: dict[str, Any] = walk(raw)
    return result
