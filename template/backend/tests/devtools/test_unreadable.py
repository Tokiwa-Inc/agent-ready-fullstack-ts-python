"""`unreadable_values` names each value that a writer's schema allows and a reader's schema
refuses, on the shapes that pydantic emits. An open reader reads an added value or variant.
`docs/adr/template/0035` and `docs/adr/template/0036`."""

from datetime import date
from enum import StrEnum
from typing import Annotated, Any, ClassVar, Literal

import pytest
from pydantic import BaseModel, ConfigDict, Field

from app.opened import OPEN, Open, OpenUnion
from devtools.unreadable import UnjudgedKeyword, UnreadableValue, unreadable_values


def schema(model: type[BaseModel]) -> dict[str, Any]:
    return model.model_json_schema()


def rules(found: list[UnreadableValue]) -> set[tuple[str, str]]:
    return {(value.rule, value.path) for value in found}


class ClosedBefore(BaseModel):
    model_config: ClassVar[ConfigDict] = ConfigDict(extra="forbid")
    install_reads: list[str] = []


class ClosedAfter(BaseModel):
    model_config: ClassVar[ConfigDict] = ConfigDict(extra="forbid")
    install_reads: list[str] = []
    package_roots: list[str] | None = None


def test_a_closed_reader_refuses_a_property_the_writer_adds() -> None:
    assert rules(unreadable_values(schema(ClosedBefore), schema(ClosedAfter))) == {
        ("property-unknown-to-closed-reader", "#/properties/package_roots")
    }


def test_a_new_reader_reads_a_closed_shape_before_its_new_optional_property() -> None:
    assert unreadable_values(schema(ClosedAfter), schema(ClosedBefore)) == []


class OpenBefore(BaseModel):
    model_config: ClassVar[ConfigDict] = ConfigDict(extra="ignore")
    name: str


class OpenAfter(BaseModel):
    model_config: ClassVar[ConfigDict] = ConfigDict(extra="ignore")
    name: str
    chosen_by: str | None = None


def test_an_open_shape_reads_an_optional_property_in_both_directions() -> None:
    assert unreadable_values(schema(OpenBefore), schema(OpenAfter)) == []
    assert unreadable_values(schema(OpenAfter), schema(OpenBefore)) == []


class CauseBefore(StrEnum):
    install_failed = "install_failed"
    merge_conflicts = "merge_conflicts"


class CauseAfter(StrEnum):
    install_failed = "install_failed"
    merge_conflicts = "merge_conflicts"
    inputs_changed = "inputs_changed"


class RepairBefore(BaseModel):
    cause: CauseBefore | None = None


class RepairAfter(BaseModel):
    cause: CauseAfter | None = None


def test_an_old_reader_refuses_an_enum_value_the_writer_adds() -> None:
    found = unreadable_values(schema(RepairBefore), schema(RepairAfter))
    assert [(value.rule, value.detail) for value in found] == [
        ("enum-value-unknown-to-reader", "['inputs_changed']")
    ]
    assert unreadable_values(schema(RepairAfter), schema(RepairBefore)) == []


class Optional_(BaseModel):
    run: str | None = None


class Required(BaseModel):
    run: str


def test_a_new_reader_refuses_a_row_that_omits_a_field_it_now_requires() -> None:
    assert ("required-field-writer-may-omit", "#") in rules(
        unreadable_values(schema(Required), schema(Optional_))
    )


def test_an_old_reader_reads_a_field_the_writer_now_requires() -> None:
    assert unreadable_values(schema(Optional_), schema(Required)) == []


class Short(BaseModel):
    reworded: Annotated[list[Annotated[str, Field(max_length=40)]], Field(max_length=8)] = []


class Long(BaseModel):
    reworded: list[str] = []


def test_a_new_reader_refuses_a_value_longer_than_a_bound_it_added() -> None:
    assert {value.rule for value in unreadable_values(schema(Short), schema(Long))} == {
        "upper-bound-lowered"
    }
    assert unreadable_values(schema(Long), schema(Short)) == []


class Page(BaseModel):
    kind: Literal["page"] = "page"
    title: str


class Table(BaseModel):
    kind: Literal["table"] = "table"
    rows: int


class Image(BaseModel):
    kind: Literal["image"] = "image"
    source: str


class BodyBefore(BaseModel):
    body: Annotated[Page | Table, Field(discriminator="kind")]


class BodyAfter(BaseModel):
    body: Annotated[Page | Table | Image, Field(discriminator="kind")]


def test_an_old_reader_refuses_a_union_variant_the_writer_adds() -> None:
    assert rules(unreadable_values(schema(BodyBefore), schema(BodyAfter))) == {
        ("variant-unknown-to-reader", "#/properties/body")
    }
    assert unreadable_values(schema(BodyAfter), schema(BodyBefore)) == []


class UntaggedBefore(BaseModel):
    body: Page | Table


class UntaggedAfter(BaseModel):
    body: Page | Table | Image


def test_a_union_without_a_discriminator_matches_its_branch_by_a_single_valued_property() -> None:
    found = unreadable_values(schema(UntaggedBefore), schema(UntaggedAfter))
    assert [(value.rule, value.detail) for value in found] == [
        ("variant-unknown-to-reader", "kind='image'")
    ]


class BoundedPage(BaseModel):
    kind: Literal["page"] = "page"
    title: Annotated[str, Field(max_length=40)]


class OptionalBefore(BaseModel):
    body: Page | None = None


class OptionalAfter(BaseModel):
    body: BoundedPage | None = None


def test_an_optional_union_reports_the_gap_of_its_matching_branch_not_of_null() -> None:
    assert rules(unreadable_values(schema(OptionalAfter), schema(OptionalBefore))) == {
        ("upper-bound-lowered", "#/properties/body/properties/title")
    }


class Node(BaseModel):
    name: str
    children: list["Node"] = []


class NodeAfter(BaseModel):
    model_config: ClassVar[ConfigDict] = ConfigDict(title="Node")
    name: str
    children: list["NodeAfter"] = []
    weight: int | None = None


def test_a_recursive_shape_ends_and_reports_no_gap_where_none_is() -> None:
    assert unreadable_values(schema(Node), schema(NodeAfter)) == []


class Leaf(BaseModel):
    model_config: ClassVar[ConfigDict] = ConfigDict(extra="forbid")
    name: str


class Pair(BaseModel):
    left: Leaf
    right: Leaf


class LeafAfter(BaseModel):
    model_config: ClassVar[ConfigDict] = ConfigDict(extra="forbid", title="Leaf")
    name: str
    colour: str | None = None


class PairAfter(BaseModel):
    left: LeafAfter
    right: LeafAfter


def test_a_shared_definition_reports_its_gap_at_each_path_that_uses_it() -> None:
    assert rules(unreadable_values(schema(Pair), schema(PairAfter))) == {
        ("property-unknown-to-closed-reader", "#/properties/left/properties/colour"),
        ("property-unknown-to-closed-reader", "#/properties/right/properties/colour"),
    }


def test_a_writer_of_null_writes_only_none() -> None:
    assert unreadable_values({"enum": [None]}, {"type": "null"}) == []


def test_a_writer_of_booleans_writes_both() -> None:
    assert rules(unreadable_values({"enum": [True]}, {"type": "boolean"})) == {
        ("enum-value-unknown-to-reader", "#")
    }
    assert unreadable_values({"enum": [True, False]}, {"type": "boolean"}) == []


def test_a_reader_keyword_it_cannot_judge_raises() -> None:
    reader = {"type": "object", "not": {"required": ["a"]}}
    with pytest.raises(UnjudgedKeyword):
        unreadable_values(reader, {"type": "object"})


class OpenRepairBefore(BaseModel):
    cause: Open[CauseBefore] | None = None


class OpenBodyBefore(BaseModel):
    body: OpenUnion[Annotated[Page | Table, Field(discriminator="kind")]]


def test_an_open_reader_reads_an_enum_value_the_writer_adds() -> None:
    assert unreadable_values(schema(OpenRepairBefore), schema(RepairAfter)) == []


def test_a_closed_reader_reads_what_an_open_writer_writes() -> None:
    assert unreadable_values(schema(RepairBefore), schema(OpenRepairBefore)) == []


class OpenCause(BaseModel):
    cause: Open[CauseBefore]


class OpenCauseAfter(BaseModel):
    cause: Open[CauseAfter]


BEFORE_0_128: Any = {
    "$defs": {
        "CauseBefore": {
            "enum": ["install_failed", "merge_conflicts"],
            "title": "CauseBefore",
            "type": "string",
        }
    },
    "properties": {"cause": {"$ref": "#/$defs/CauseBefore", OPEN: True}},
    "required": ["cause"],
    "title": "OpenCause",
    "type": "object",
}
"""What a build before 0.128.0 published for `OpenCause`: no branch for an unknown value."""


def test_a_reader_before_0_128_reads_a_value_that_this_build_adds_to_an_open_enum() -> None:
    assert unreadable_values(BEFORE_0_128, schema(OpenCauseAfter)) == []


def test_this_build_reads_what_an_open_writer_before_0_128_writes() -> None:
    assert unreadable_values(schema(OpenCause), BEFORE_0_128) == []


class OpenDated(BaseModel):
    on: Open[date]


class PlainDated(BaseModel):
    on: str


def test_an_open_reader_still_refuses_a_string_that_its_type_refuses() -> None:
    assert rules(unreadable_values(schema(OpenDated), schema(PlainDated))) == {
        ("constraint-changed", "#/properties/on")
    }


def test_an_open_reader_reads_a_union_variant_the_writer_adds() -> None:
    assert unreadable_values(schema(OpenBodyBefore), schema(BodyAfter)) == []


class Mixed(BaseModel):
    opened: Open[CauseBefore]
    closed: CauseBefore


class MixedAfter(BaseModel):
    opened: CauseAfter
    closed: CauseAfter


def test_an_open_field_does_not_open_a_closed_field_of_the_same_enum() -> None:
    assert rules(unreadable_values(schema(Mixed), schema(MixedAfter))) == {
        ("enum-value-unknown-to-reader", "#/properties/closed")
    }


class OpenNumbered(BaseModel):
    cause: Open[CauseBefore] | int


def test_an_open_reader_still_refuses_a_type_it_does_not_read() -> None:
    assert rules(unreadable_values(schema(OpenRepairBefore), schema(OpenNumbered))) == {
        ("type-unknown-to-reader", "#/properties/cause")
    }


class Acting(BaseModel):
    name: str
    acting_for: "Acting | None" = None


class ActingNamed(BaseModel):
    name: Annotated[str, Field(max_length=10)]
    acting_for: "ActingNamed | None" = None


def test_a_shape_that_holds_itself_through_an_optional_field_ends() -> None:
    assert unreadable_values(schema(Acting), schema(Acting)) == []
    assert rules(unreadable_values(schema(ActingNamed), schema(Acting))) == {
        ("upper-bound-lowered", "#/properties/name"),
        ("upper-bound-lowered", "#/properties/acting_for/properties/name"),
    }


def test_a_branch_that_fails_does_not_vouch_for_what_it_judged_on_the_way() -> None:
    definitions = {
        "B": {
            "type": "object",
            "properties": {"a": {"anyOf": [{"$ref": "#/$defs/A"}, {"type": "null"}]}},
            "required": ["a"],
        },
        "C": {"type": "object", "properties": {"b": {"$ref": "#/$defs/B"}}, "required": ["b"]},
    }

    def holding(*x: int) -> dict[str, Any]:
        return {
            "type": "object",
            "properties": {"b": {"$ref": "#/$defs/B"}, "x": {"enum": list(x)}},
            "required": ["b", "x"],
        }

    reader = {
        "$defs": {**definitions, "A": holding(1)},
        "anyOf": [{"$ref": "#/$defs/A"}, {"$ref": "#/$defs/C"}],
    }
    writer = {"$defs": {**definitions, "A": holding(1, 2)}, "$ref": "#/$defs/A"}

    assert unreadable_values(reader, writer) != []
