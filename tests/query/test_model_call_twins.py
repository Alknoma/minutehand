"""An agent that exports its own telemetry while its model calls are recorded on the wire (the default) leaves two
spans of each call that share no id: its own and the proxy's. The read model counts each call once, the agent's own
span, and a wire span with no exported twin still counts. The run is the read model's own fixture, with the spans of
two more calls added to its world: one the agent exported and the proxy also recorded, and one only the proxy saw."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path

from minutehand.adapters.query.reader import open_model, query
from minutehand.adapters.store.sqlite import SqliteStore
from minutehand.application.run_clock import RunClock
from minutehand.domain.telemetry import Attribute, IntValue, ReceivedSpan, SpanSource, StringValue
from tests.query.fixture import PRICES, T0, build_fixture

EXPORTED = "e1e1e1e1e1e1e1e1"
TWIN = "f2f2f2f2f2f2f2f2"
ALONE = "c3c3c3c3c3c3c3c3"


def _call(span_id: str, trace_id: str, began: datetime, tokens: tuple[int, int]) -> ReceivedSpan:
    return ReceivedSpan(
        trace_id=trace_id,
        span_id=span_id,
        name="chat gpt-test",
        start=began,
        end=began + timedelta(milliseconds=5),
        attributes=[
            Attribute(key="gen_ai.operation.name", value=StringValue(value="chat")),
            Attribute(key="gen_ai.request.model", value=StringValue(value="gpt-test")),
            Attribute(key="gen_ai.usage.input_tokens", value=IntValue(value=tokens[0])),
            Attribute(key="gen_ai.usage.output_tokens", value=IntValue(value=tokens[1])),
        ],
    )


def test_a_call_the_agent_exported_and_the_wire_recorded_counts_once_and_costs_once(tmp_path: Path) -> None:
    run = build_fixture(tmp_path / "state")
    world = SqliteStore(run.state / "runs" / run.run_id / "world.db", run.run_id, RunClock(T0))
    began = datetime.now(UTC)
    world.receive([_call(EXPORTED, "1" * 32, began, (500, 40))], source=SpanSource.RECEIVED)
    world.receive(
        [
            _call(TWIN, "2" * 32, began + timedelta(milliseconds=1), (500, 40)),
            _call(ALONE, "3" * 32, began + timedelta(milliseconds=10), (300, 20)),
        ],
        source=SpanSource.WIRE,
    )
    world.close()

    ids = f"('{EXPORTED}', '{TWIN}', '{ALONE}')"
    db = open_model(run.state, run.run_id, PRICES)
    try:
        added = query(
            db, f"SELECT span_id, source, cost FROM model_calls WHERE span_id IN {ids} ORDER BY span_id"
        ).records()
        acted = query(db, f"SELECT span_id FROM actions WHERE span_id IN {ids} ORDER BY span_id")
        spans = query(db, f"SELECT COUNT(*) AS n FROM spans WHERE span_id = '{TWIN}'").records()
    finally:
        db.close()

    assert added == [
        {"span_id": ALONE, "source": "wire", "cost": (300 * 2.0 + 20 * 8.0) / 1_000_000},
        {"span_id": EXPORTED, "source": "received", "cost": (500 * 2.0 + 40 * 8.0) / 1_000_000},
    ], "the exported span is the call, its wire twin is not counted, and the lone wire span still is"
    assert [r["span_id"] for r in acted.records()] == [ALONE, EXPORTED], "the run's actions list each call once"
    assert spans == [{"n": 1}], "the twin is still a span the run received: only counting leaves it out"
    # Mutation: `agent_model_calls` returning every model-call span (no `twins`) adds a row for TWIN, at its cost.
