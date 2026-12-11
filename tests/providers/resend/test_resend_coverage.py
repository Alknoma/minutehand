"""Every operation of Resend's OpenAPI description (https://github.com/resend/resend-openapi, `resend.yaml`, committed
as `tests/data/resend/resend_openapi.yaml`, info.version 1.5.1) is served or refused by name: three are served, and
every other answers 501 naming its method and path."""

from __future__ import annotations

import re
from datetime import UTC, datetime
from pathlib import Path

import pytest
import yaml
from starlette.testclient import TestClient

from minutehand.adapters.providers.resend.provider import build
from minutehand.adapters.store.sqlite import SqliteStore
from minutehand.application.run_clock import RunClock
from minutehand.domain.errors import NotServed

DESCRIPTION = Path(__file__).parents[2] / "data" / "resend" / "resend_openapi.yaml"
SERVED = {("POST", "/emails"), ("GET", "/emails"), ("GET", "/emails/{email_id}")}
METHODS = ("get", "post", "patch", "put", "delete")


def _operations() -> list[tuple[str, str]]:
    found: object = yaml.safe_load(DESCRIPTION.read_text())
    assert isinstance(found, dict)
    paths = found["paths"]
    assert isinstance(paths, dict)
    return sorted(
        (method.upper(), str(path))
        for path, ops in paths.items()
        if isinstance(ops, dict)
        for method in ops
        if method in METHODS
    )


def test_the_committed_description_is_resends() -> None:
    found: object = yaml.safe_load(DESCRIPTION.read_text())
    assert isinstance(found, dict)
    assert found["info"]["title"] == "Resend" and found["info"]["version"] == "1.5.1"
    assert found["servers"] == [{"url": "https://api.resend.com"}]


def test_the_served_operations_are_in_the_description() -> None:
    assert set(_operations()) >= SERVED


@pytest.mark.parametrize(("method", "path"), [op for op in _operations() if op not in SERVED])
def test_every_other_operation_is_refused_by_name(method: str, path: str, tmp_path: Path) -> None:
    clock = RunClock(datetime(2026, 9, 14, tzinfo=UTC))
    app = build().app(SqliteStore(tmp_path / "world.db", "run", clock), clock)
    concrete = re.sub(r"\{[^}]+\}", "x1", path)
    with TestClient(app) as client, pytest.raises(NotServed, match=re.escape(f"{method} {concrete}")):
        client.request(method, concrete, json={})
