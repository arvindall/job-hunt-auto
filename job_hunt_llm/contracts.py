"""JSON contracts and early-exit validation for model output."""

from __future__ import annotations

from dataclasses import dataclass
import json
import re
from typing import Any, Callable, Literal, Mapping, Sequence

ValueKind = Literal["string", "integer", "number", "boolean", "array", "object"]

# Anthropic structured outputs allow at most 16 union-typed parameters per request. Every
# nullable field is a union (a type array), so nullable fields count towards this limit.
MAX_UNION_PARAMETERS = 16

_UNSUPPORTED_KEYWORDS = frozenset(
    {
        "minimum",
        "maximum",
        "multipleOf",
        "minLength",
        "maxLength",
        "maxItems",
        "uniqueItems",
        "patternProperties",
    }
)

_FENCE = re.compile(
    r"\A```[A-Za-z0-9_+-]*[ \t]*\r?\n(?P<body>.*?)\r?\n?[ \t]*```\Z", re.DOTALL
)


class ContractViolation(ValueError):
    """Raised without embedding raw model output in an exception or log."""


@dataclass(frozen=True)
class Violation:
    """A semantic problem found by a validator after the contract itself was satisfied.

    `code` is a short stable identifier that is safe to write to the usage ledger.
    `message` is shown to the model on the next attempt. It may quote values taken from the
    response or the source text, so it is never written to the ledger.
    """

    code: str
    message: str


# A validator receives the contract-valid data and the guarded source text, and returns the
# problems it found (an empty sequence means the data is acceptable).
Validator = Callable[[dict[str, Any], str], Sequence[Violation]]


def _kind_matches(kind: str, value: Any) -> bool:
    if kind == "string":
        return isinstance(value, str)
    if kind == "integer":
        return isinstance(value, int) and not isinstance(value, bool)
    if kind == "number":
        return isinstance(value, (int, float)) and not isinstance(value, bool)
    if kind == "boolean":
        return isinstance(value, bool)
    if kind == "array":
        return isinstance(value, list)
    return isinstance(value, dict)


@dataclass(frozen=True)
class FieldSpec:
    """One field of a contract.

    `items` types the elements of an array. `properties` types the fields of an object; all of
    them are required and no others are allowed, which is what strict structured-output modes
    demand. An array without `items` or an object without `properties` is still accepted for
    backwards compatibility, but `strict_schema_problems` flags it.
    """

    kind: ValueKind
    nullable: bool = False
    allowed_values: tuple[Any, ...] = ()
    items: "FieldSpec | None" = None
    properties: "Mapping[str, FieldSpec] | None" = None

    def json_schema(self) -> dict[str, Any]:
        schema: dict[str, Any] = {
            "type": [self.kind, "null"] if self.nullable else self.kind
        }
        if self.allowed_values:
            schema["enum"] = [*self.allowed_values, *([None] if self.nullable else [])]
        if self.kind == "array" and self.items is not None:
            schema["items"] = self.items.json_schema()
        if self.kind == "object" and self.properties is not None:
            schema.update(_object_schema(self.properties, allow_additional=False))
        return schema

    def violation_path(self, value: Any, path: str) -> str | None:
        """Path of the first element that breaks the contract, or None if the value conforms.

        Only field names and array indexes appear in the path, never values.
        """
        if value is None:
            return None if self.nullable else path
        if not _kind_matches(self.kind, value):
            return path
        if self.allowed_values and value not in self.allowed_values:
            return path
        if self.kind == "array" and self.items is not None:
            for index, element in enumerate(value):
                problem = self.items.violation_path(element, f"{path}[{index}]")
                if problem is not None:
                    return problem
        if self.kind == "object" and self.properties is not None:
            if set(value) - set(self.properties):
                return path
            for name, spec in self.properties.items():
                if name not in value:
                    return f"{path}.{name}"
                problem = spec.violation_path(value[name], f"{path}.{name}")
                if problem is not None:
                    return problem
        return None

    def accepts(self, value: Any) -> bool:
        return self.violation_path(value, "value") is None


def _object_schema(
    properties: Mapping[str, FieldSpec], *, allow_additional: bool
) -> dict[str, Any]:
    return {
        "properties": {name: spec.json_schema() for name, spec in properties.items()},
        "required": list(properties),
        "additionalProperties": allow_additional,
    }


def strict_schema_problems(
    schema: Mapping[str, Any], *, max_unions: int = MAX_UNION_PARAMETERS
) -> list[str]:
    """Problems that stop a schema working in strict structured-output modes.

    Checks what Groq strict mode and Claude structured outputs both document: every object
    declares its properties, requires all of them and forbids extra ones; arrays declare their
    item type; unsupported keywords are absent; and union-typed parameters stay within the
    Claude per-request limit.
    """
    problems: list[str] = []
    unions = 0

    def walk(node: Any, path: str) -> None:
        nonlocal unions
        if not isinstance(node, Mapping):
            problems.append(f"{path}: schema node is not an object")
            return
        node_type = node.get("type")
        types = node_type if isinstance(node_type, list) else [node_type]
        if (isinstance(node_type, list) and len(node_type) > 1) or "anyOf" in node:
            unions += 1
        for keyword in sorted(_UNSUPPORTED_KEYWORDS & set(node)):
            problems.append(f"{path}: keyword {keyword!r} is not supported")
        if node.get("minItems", 0) > 1:
            problems.append(f"{path}: minItems must be 0 or 1")
        if "object" in types:
            properties = node.get("properties")
            if not isinstance(properties, Mapping):
                problems.append(f"{path}: object has no declared properties")
            else:
                if node.get("additionalProperties") is not False:
                    problems.append(f"{path}: additionalProperties must be false")
                if set(node.get("required", ())) != set(properties):
                    problems.append(f"{path}: every property must be required")
                for name, child in properties.items():
                    walk(child, f"{path}.{name}")
        if "array" in types:
            items = node.get("items")
            if items is None:
                problems.append(f"{path}: array has no typed items")
            else:
                walk(items, f"{path}[]")

    walk(schema, "$")
    if unions > max_unions:
        problems.append(
            f"schema has {unions} union-typed parameters; the limit is {max_unions}"
        )
    return problems


def strip_single_code_fence(text: str) -> str:
    """Remove one Markdown code fence that wraps the whole text; otherwise return it unchanged.

    The inner text is still fully validated afterwards. Text with prose around the fence, or
    with more than one fenced block, is left alone so it fails validation as before.
    """
    match = _FENCE.match(text.strip())
    if match is None or "```" in match.group("body"):
        return text
    return match.group("body")


@dataclass(frozen=True)
class JSONContract:
    name: str
    fields: dict[str, FieldSpec]
    allow_additional_fields: bool = False

    def json_schema(self) -> dict[str, Any]:
        return {
            "type": "object",
            **_object_schema(self.fields, allow_additional=self.allow_additional_fields),
        }

    def strict_problems(self, *, max_unions: int = MAX_UNION_PARAMETERS) -> list[str]:
        return strict_schema_problems(self.json_schema(), max_unions=max_unions)

    def prompt_rules(self) -> str:
        return (
            "Return exactly one JSON object matching this schema. "
            "Never invent values; use null only for fields declared nullable. "
            f"Schema: {json.dumps(self.json_schema(), sort_keys=True)}"
        )

    def validate_text(self, text: str) -> dict[str, Any]:
        try:
            value = json.loads(strip_single_code_fence(text))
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
            problem = spec.violation_path(value[name], name)
            if problem is not None:
                raise ContractViolation(f"field {problem!r} violates its contract")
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
