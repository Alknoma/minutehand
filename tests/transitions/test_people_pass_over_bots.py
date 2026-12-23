"""The people engine passes over bot users: another app's bot in the team's chat never acts and holds no account a
provider could find work for, so nothing is looked up for it."""

from __future__ import annotations

from pathlib import Path

from minutehand.adapters.providers.google_workspace.provider import build
from minutehand.adapters.providers.google_workspace.seed import WorkspaceSeed
from minutehand.adapters.store.sqlite import SqliteStore
from minutehand.application.run_clock import RunClock
from minutehand.domain.scenario import Account, Person, ProviderSeed, Scenario, Silent
from tests.providers.google_workspace.drive_world import START
from tests.support.people import people_engine


async def test_the_engine_playing_google_looks_for_each_human_and_never_asks_about_a_bot(tmp_path: Path) -> None:
    """Google holds no account for a bot (`held_email` refuses one with no email), so asking what waits on it
    refused the whole run at its first wake, as it did downstream with a helpdesk bot in the team's Slack."""
    scenario = Scenario(
        name="team_with_a_bot",
        owner="mara",
        starts_at=START,
        transitions_on=["google_workspace"],
        people=[
            Person(key="mara", name="Mara Lin", email="mara@example.com", reply=Silent()),
            Person(key="alerts", name="Alerts", account=Account.BOT, reply=Silent()),
        ],
        provider_seeds=[ProviderSeed(provider="google_workspace", body=WorkspaceSeed().model_dump_json())],
    )
    clock = RunClock(START)
    store = SqliteStore(tmp_path / "world.db", "root", clock)
    provider = build()
    provider.seed(scenario, store)
    looked = await people_engine(scenario, {"google_workspace": provider}, None).look(store, clock)
    assert all(b.person != "alerts" for b in looked.booked)
