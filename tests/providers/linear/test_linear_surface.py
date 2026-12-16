"""The provider's surface is Linear's: every root field of Linear's published schema (`surface.QUERY`,
`surface.MUTATION`, from `packages/sdk/src/schema.graphql` in https://github.com/linear/linear at `c63e12e`) is served
or refused by name with the shared not-served refusal, and so is every field of a served type; a field the schema
does not have is Linear's validation error, never a 501, which would tell an agent Linear has it."""

from __future__ import annotations

import httpx
import pytest

from minutehand.adapters.providers.linear import surface, wire
from minutehand.adapters.providers.linear.execute import NESTED_ARGUMENTS, ROOT_ARGUMENTS
from tests.providers.linear.linear_workspace import Workspace, errors, post, unserved

UNSERVED_QUERY = sorted(set(surface.QUERY) - surface.SERVED_QUERY)
UNSERVED_MUTATION = sorted(set(surface.MUTATION) - surface.SERVED_MUTATION)


def test_the_schema_tables_hold_every_root_field_and_the_served_ones_among_them() -> None:
    assert (len(surface.QUERY), len(surface.MUTATION)) == (167, 351)
    assert set(surface.QUERY) >= surface.SERVED_QUERY and set(surface.MUTATION) >= surface.SERVED_MUTATION
    assert (len(surface.SERVED_QUERY), len(surface.SERVED_MUTATION)) == (20, 10)
    assert len(UNSERVED_QUERY) + len(UNSERVED_MUTATION) == 488


def test_every_served_field_is_one_linears_schema_gives_its_type() -> None:
    for type_name, fields in surface.SERVED_FIELDS.items():
        assert fields <= set(surface.OBJECTS[type_name]), (type_name, sorted(fields - set(surface.OBJECTS[type_name])))


def test_every_served_argument_and_input_key_is_one_linears_schema_gives() -> None:
    for name, arguments in ROOT_ARGUMENTS.items():
        held = surface.QUERY[name] if name in surface.QUERY else surface.MUTATION[name]
        assert arguments <= set(held.arguments), name
    assert {a for fields in surface.OBJECTS.values() for f in fields.values() for a in f.arguments} >= NESTED_ARGUMENTS
    for type_name, keys in wire.SERVED_INPUT.items():
        assert keys <= set(surface.INPUTS[type_name]), (type_name, sorted(keys - set(surface.INPUTS[type_name])))


@pytest.mark.parametrize("name", UNSERVED_QUERY)
async def test_a_query_field_not_served_is_refused_501_naming_it_and_writes_nothing(
    workspace: Workspace, client: httpx.AsyncClient, name: str
) -> None:
    before = workspace.store.head()
    field = surface.QUERY[name]
    arguments = "(" + ", ".join(f'{a}: "x"' for a in field.required) + ")" if field.required else ""
    selection = "" if field.leaf else " { __typename }"
    answered = await post(client, f"{{ {name}{arguments}{selection} }}")
    assert unserved(answered) == f"the query field `{name}`"
    assert workspace.store.head() == before


@pytest.mark.parametrize("name", UNSERVED_MUTATION)
async def test_a_mutation_field_not_served_is_refused_501_naming_it_and_writes_nothing(
    workspace: Workspace, client: httpx.AsyncClient, name: str
) -> None:
    before = workspace.store.head()
    field = surface.MUTATION[name]
    arguments = "(" + ", ".join(f'{a}: "x"' for a in field.required) + ")" if field.required else ""
    selection = "" if field.leaf else " { __typename }"
    answered = await post(client, f"mutation {{ {name}{arguments}{selection} }}")
    assert unserved(answered) == f"the mutation field `{name}`"
    assert workspace.store.head() == before


async def test_a_field_linear_has_and_this_fake_does_not_serve_is_refused_by_name(client: httpx.AsyncClient) -> None:
    assert unserved(await post(client, "{ viewer { id timezone } }")) == "`User.timezone`"
    assert unserved(await post(client, "{ issues { nodes { id project { id } } } }")) == "`Issue.project`"


async def test_an_argument_linear_has_and_this_fake_does_not_serve_is_refused_by_name(
    client: httpx.AsyncClient,
) -> None:
    answered = await post(client, "{ issues(sort: []) { nodes { id } } }")
    assert unserved(answered) == "the argument `sort` of `Query.issues`"


async def test_a_field_linears_schema_does_not_have_is_its_validation_error(client: httpx.AsyncClient) -> None:
    """Observed: `{ nosuchfield }` is 400 `Cannot query field "nosuchfield" on type "Query".`, code
    GRAPHQL_VALIDATION_FAILED, type "graphql error" (https://github.com/brekkylab/backlot/issues/372)."""
    found = errors(await post(client, "{ nosuchfield }"), 400)
    assert found == [
        {
            "message": 'Cannot query field "nosuchfield" on type "Query".',
            "locations": [{"line": 1, "column": 3}],
            "extensions": {
                "http": {"status": 400, "headers": {}},
                "code": "GRAPHQL_VALIDATION_FAILED",
                "type": "graphql error",
                "userError": True,
            },
        }
    ]


async def test_a_misspelt_field_graphql_would_suggest_another_for_is_refused(client: httpx.AsyncClient) -> None:
    """Whether Linear adds graphql-js's "Did you mean" to the refusal is not recorded, so it is refused by name."""
    assert "a field Linear would suggest another for" in unserved(await post(client, "{ viewer { nmae } }"))
