"""JSON contracts and early-exit validation for model output."""

from __future__ import annotations

from dataclasses import dataclass
import json
from typing import Any, Literal

ValueKind = Literal["string", "integer", "number", "boolean", "array", "object"]


class ContractViolation(ValueError):
    """Raised without embedding raw model output in an exception or log."""


@dataclass(frozen=True)
class FieldSpec:
    kind: ValueKind
    nullable: bool = False
    allowed_values: tuple[Any, ...] = ()

    def json_schema(self) -> dict[str, Any]:
        schema: dict[str, Any] = {"type": self.kind}
        if self.nullable:
            schema["type"] = [self.kind, "null"]
        if self.allowed_values:
            schema["enum"] = [*self.allowed_values, *([None] if self.nullable else [])]
        return schema

    def accepts(self, value: Any) -> bool:
        if value is None:
            return self.nullable
        if self.kind == "string":
            matches_kind = isinstance(value, str)
        elif self.kind == "integer":
            matches_kind = isinstance(value, int) and not isinstance(value, bool)
        elif self.kind == "number":
            matches_kind = isinstance(value, (int, float)) and not isinstance(value, bool)
        elif self.kind == "boolean":
            matches_kind = isinstance(value, bool)
        elif self.kind == "array":
            matches_kind = isinstance(value, list)
        else:
            matches_kind = isinstance(value, dict)
        return matches_kind and (
            not self.allowed_values or value in self.allowed_values
        )


@dataclass(frozen=True)
class JSONContract:
    name: str
    fields: dict[str, FieldSpec]
    allow_additional_fields: bool = False

    def json_schema(self) -> dict[str, Any]:
        return {
            "type": "object",
            "properties": {
                field_name: field_spec.json_schema()
                for field_name, field_spec in self.fields.items()
            },
            "required": list(self.fields),
            "additionalProperties": self.allow_additional_fields,
        }

    def prompt_rules(self) -> str:
        return (
            "Return exactly one JSON object matching this schema. "
            "Never invent values; use null only for fields declared nullable. "
            f"Schema: {json.dumps(self.json_schema(), sort_keys=True)}"
        )

    def validate_text(self, text: str) -> dict[str, Any]:
        try:
            value = json.loads(text)
        except json.JSONDecodeError as error:
            raise ContractViolation(
                "response is not valid JSON" + _describe_unparseable(text)
            ) from error
        return self.validate_value(value)

    def validate_value(self, value: Any) -> dict[str, Any]:
        if not isinstance(value, dict):
            raise ContractViolation("response must be a JSON object")

        missing = set(self.fields) - set(value)
        if missing:
            raise ContractViolation("response is missing required fields")

        unexpected = set(value) - set(self.fields)
        if unexpected and not self.allow_additional_fields:
            raise ContractViolation("response has unexpected fields")

        for name, spec in self.fields.items():
            if not spec.accepts(value[name]):
                raise ContractViolation(f"field {name!r} violates its contract")
        return value


def _describe_unparseable(text: str) -> str:
    """Content-free hint about why a response did not parse. Never echoes the text."""
    stripped = text.strip()
    if not stripped:
        return " (empty response)"
    if stripped.startswith("```"):
        return " (wrapped in a Markdown code fence)"
    if "{" in stripped and "}" in stripped:
        return " (other text around a JSON object)"
    return ""
