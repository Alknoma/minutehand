"""A Linear personal API key is sent as the whole header, "Authorization: <API_KEY>"
(https://linear.app/developers/graphql): under `minutehand serve`, a world that claims such a key answers the calls
that carry it, two worlds at once, each its own."""

from __future__ import annotations

import json
import ssl
from collections.abc import Iterator

import httpx
import pytest

from minutehand.adapters.control.wire import Claims, CreateWorld
from minutehand.domain.scenario import Seed
from minutehand.testing.background import serve_in_background
from minutehand.testing.client import MinutehandClient
from minutehand.testing.world import OpenWorld


@pytest.fixture(scope="module")
def served(tmp_path_factory: pytest.TempPathFactory) -> Iterator[tuple[MinutehandClient, dict[str, str]]]:
    with serve_in_background(tmp_path_factory.mktemp("serve")) as url, MinutehandClient(url) as client:
        yield client, client.environment()


def _seed(team: str, key: str) -> Seed:
    return Seed.model_validate(
        {
            "name": f"linear_{team.lower()}",
            "starts_at": "2026-09-01T09:00:00Z",
            "people": [{"key": "owen", "name": "Owen Owner", "email": "owen@example.com", "reply": {"kind": "silent"}}],
            "tickets": [{"provider": "linear", "project": team, "title": f"Only {team} has this"}],
            "provider_seeds": [{"provider": "linear", "body": json.dumps({"keys": [{"key": key}]})}],
        }
    )


def test_a_world_claiming_a_bare_linear_key_answers_the_calls_that_carry_it(
    served: tuple[MinutehandClient, dict[str, str]],
) -> None:
    client, environment = served
    keys = {"Harbour": "lin_api_harbourkey", "Estuary": "lin_api_estuarykey"}
    worlds = [
        OpenWorld(client, client.create_world(CreateWorld(seed=_seed(team, key), claims=Claims(tokens=[key]))))
        for team, key in keys.items()
    ]
    try:
        trust = ssl.create_default_context(cafile=environment["SSL_CERT_FILE"])
        with httpx.Client(proxy=environment["HTTPS_PROXY"], verify=trust, trust_env=False, timeout=30) as http:
            for team, key in keys.items():
                answered = http.post(
                    "https://api.linear.app/graphql",
                    json={"query": "{ issues { nodes { title team { name } } } }"},
                    headers={"Authorization": key},
                )
                assert answered.status_code == 200, answered.text
                assert answered.json() == {
                    "data": {"issues": {"nodes": [{"title": f"Only {team} has this", "team": {"name": team}}]}}
                }
        assert all(w.unmatched_calls() == [] for w in worlds)
    finally:
        for world in worlds:
            client.close_world(world.world_id)
