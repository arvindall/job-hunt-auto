import unittest

import llm_test_support  # noqa: F401  (puts the repo root on sys.path)

from job_hunt_llm import (
    ContractViolation,
    FieldSpec,
    JSONContract,
    strict_schema_problems,
)
from job_hunt_llm.contracts import MAX_UNION_PARAMETERS, strip_single_code_fence


def record_contract() -> JSONContract:
    return JSONContract(
        "job_record",
        {
            "title": FieldSpec("string"),
            "skills": FieldSpec("array", items=FieldSpec("string")),
            "salary": FieldSpec(
                "object",
                nullable=True,
                properties={
                    "min": FieldSpec("integer", nullable=True),
                    "max": FieldSpec("integer", nullable=True),
                    "currency": FieldSpec("string", nullable=True),
                },
            ),
            "offices": FieldSpec(
                "array",
                items=FieldSpec(
                    "object",
                    properties={
                        "city": FieldSpec("string"),
                        "remote": FieldSpec("boolean"),
                    },
                ),
            ),
        },
    )


def good_record(**changes):
    record = {
        "title": "Engineer",
        "skills": ["Go", "SQL"],
        "salary": {"min": 100, "max": 120, "currency": "CAD"},
        "offices": [{"city": "Toronto", "remote": True}],
    }
    record.update(changes)
    return record


class NestedValidationTests(unittest.TestCase):
    def violation(self, record) -> str:
        with self.assertRaises(ContractViolation) as caught:
            record_contract().validate_value(record)
        return str(caught.exception)

    def test_accepts_a_valid_nested_record(self) -> None:
        record = good_record()
        self.assertEqual(record_contract().validate_value(record), record)

    def test_accepts_null_for_a_nullable_object(self) -> None:
        record_contract().validate_value(good_record(salary=None))

    def test_accepts_nulls_inside_a_nested_object(self) -> None:
        record_contract().validate_value(
            good_record(salary={"min": None, "max": None, "currency": None})
        )

    def test_names_the_array_element_with_the_wrong_type(self) -> None:
        self.assertEqual(
            self.violation(good_record(skills=["Go", 7])),
            "field 'skills[1]' violates its contract",
        )

    def test_names_the_nested_field_with_the_wrong_type(self) -> None:
        message = self.violation(
            good_record(salary={"min": "high", "max": 120, "currency": "CAD"})
        )
        self.assertEqual(message, "field 'salary.min' violates its contract")

    def test_names_a_missing_nested_field(self) -> None:
        message = self.violation(good_record(salary={"min": 1, "max": 2}))
        self.assertEqual(message, "field 'salary.currency' violates its contract")

    def test_rejects_an_unexpected_nested_field(self) -> None:
        message = self.violation(
            good_record(salary={"min": 1, "max": 2, "currency": "CAD", "bonus": 3})
        )
        self.assertEqual(message, "field 'salary' violates its contract")

    def test_names_the_field_inside_an_array_of_objects(self) -> None:
        message = self.violation(good_record(offices=[{"city": 1, "remote": True}]))
        self.assertEqual(message, "field 'offices[0].city' violates its contract")

    def test_messages_never_include_values(self) -> None:
        message = self.violation(good_record(skills=["secret-value", 7]))
        self.assertNotIn("secret-value", message)

    def test_untyped_arrays_and_objects_are_still_accepted(self) -> None:
        contract = JSONContract(
            "legacy", {"a": FieldSpec("array"), "o": FieldSpec("object")}
        )
        contract.validate_value({"a": [1, "x", None], "o": {"k": 1}})


class SchemaExportTests(unittest.TestCase):
    def test_exports_items_and_nested_properties(self) -> None:
        schema = record_contract().json_schema()

        self.assertEqual(
            schema["properties"]["skills"],
            {"type": "array", "items": {"type": "string"}},
        )
        salary = schema["properties"]["salary"]
        self.assertEqual(salary["type"], ["object", "null"])
        self.assertEqual(salary["required"], ["min", "max", "currency"])
        self.assertIs(salary["additionalProperties"], False)
        self.assertEqual(salary["properties"]["min"]["type"], ["integer", "null"])
        office = schema["properties"]["offices"]["items"]
        self.assertEqual(office["required"], ["city", "remote"])
        self.assertIs(office["additionalProperties"], False)


class StrictSchemaLinterTests(unittest.TestCase):
    def test_a_fully_typed_contract_has_no_problems(self) -> None:
        self.assertEqual(record_contract().strict_problems(), [])

    def test_flags_an_array_without_an_item_type(self) -> None:
        contract = JSONContract("x", {"skills": FieldSpec("array")})
        self.assertIn("$.skills: array has no typed items", contract.strict_problems())

    def test_flags_an_object_without_properties(self) -> None:
        contract = JSONContract("x", {"salary": FieldSpec("object")})
        self.assertIn(
            "$.salary: object has no declared properties", contract.strict_problems()
        )

    def test_flags_additional_properties_being_allowed(self) -> None:
        contract = JSONContract(
            "x", {"a": FieldSpec("string")}, allow_additional_fields=True
        )
        self.assertIn(
            "$: additionalProperties must be false", contract.strict_problems()
        )

    def test_flags_properties_that_are_not_required(self) -> None:
        schema = {
            "type": "object",
            "properties": {"a": {"type": "string"}, "b": {"type": "string"}},
            "required": ["a"],
            "additionalProperties": False,
        }
        self.assertIn("$: every property must be required", strict_schema_problems(schema))

    def test_flags_unsupported_keywords(self) -> None:
        schema = {
            "type": "object",
            "properties": {"a": {"type": "string", "minLength": 2}},
            "required": ["a"],
            "additionalProperties": False,
        }
        self.assertIn(
            "$.a: keyword 'minLength' is not supported", strict_schema_problems(schema)
        )

    def test_counts_nullable_fields_against_the_union_limit(self) -> None:
        def contract(count: int) -> JSONContract:
            return JSONContract(
                "x",
                {f"f{i}": FieldSpec("string", nullable=True) for i in range(count)},
            )

        self.assertEqual(contract(MAX_UNION_PARAMETERS).strict_problems(), [])
        problems = contract(MAX_UNION_PARAMETERS + 1).strict_problems()
        self.assertEqual(len(problems), 1)
        self.assertIn("union-typed parameters", problems[0])

    def test_nested_problems_carry_their_path(self) -> None:
        contract = JSONContract(
            "x",
            {
                "offices": FieldSpec(
                    "array",
                    items=FieldSpec(
                        "object", properties={"tags": FieldSpec("array")}
                    ),
                )
            },
        )
        self.assertIn(
            "$.offices[].tags: array has no typed items", contract.strict_problems()
        )


class CodeFenceTests(unittest.TestCase):
    def contract(self) -> JSONContract:
        return JSONContract("x", {"title": FieldSpec("string")})

    def test_accepts_one_json_fence(self) -> None:
        self.assertEqual(
            self.contract().validate_text('```json\n{"title": "A"}\n```'),
            {"title": "A"},
        )

    def test_accepts_a_bare_fence(self) -> None:
        self.assertEqual(
            self.contract().validate_text('```\n{"title": "A"}\n```'), {"title": "A"}
        )

    def test_accepts_a_fence_with_surrounding_whitespace(self) -> None:
        self.assertEqual(
            self.contract().validate_text('\n  ```json\n{"title": "A"}\n```  \n'),
            {"title": "A"},
        )

    def test_still_rejects_prose_around_the_fence(self) -> None:
        with self.assertRaises(ContractViolation) as caught:
            self.contract().validate_text('Here you go:\n```json\n{"title": "A"}\n```')
        self.assertIn("other text", str(caught.exception))

    def test_leaves_two_fenced_blocks_alone(self) -> None:
        text = '```json\n{"title": "A"}\n```\n\n```json\n{"title": "B"}\n```'
        self.assertEqual(strip_single_code_fence(text), text)
        with self.assertRaises(ContractViolation):
            self.contract().validate_text(text)

    def test_fenced_garbage_still_fails_with_a_fence_hint(self) -> None:
        with self.assertRaises(ContractViolation) as caught:
            self.contract().validate_text("```\nnot json\n```")
        self.assertIn("code fence", str(caught.exception))

    def test_inner_json_is_still_checked_against_the_contract(self) -> None:
        with self.assertRaises(ContractViolation) as caught:
            self.contract().validate_text('```json\n{"title": 5}\n```')
        self.assertEqual(str(caught.exception), "field 'title' violates its contract")


if __name__ == "__main__":
    unittest.main()
