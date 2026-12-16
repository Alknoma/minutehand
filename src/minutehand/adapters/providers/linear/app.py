"""Linear's GraphQL endpoint, as an ASGI app over the run's store and clock.

One route: `POST /graphql` ("Linear's GraphQL endpoint is: https://api.linear.app/graphql",
https://linear.app/developers/graphql), also answered at `/graphql/` and `/GRAPHQL` (observed: "`/graphql/` and
`/GRAPHQL` 200, served as /graphql", https://github.com/brekkylab/backlot/issues/372, section 5). Any other path or
method is refused by name: Linear answers them in Express's and Apollo's own pages, which this fake does not reproduce.

Who calls is the user the key in `Authorization` names: a personal API key is sent bare ("Authorization:
<API_KEY>") and an OAuth token after `Bearer` (https://linear.app/developers/graphql). A key the scenario seeded acts
as its user; any other, or none, acts as the agent. Minutehand does not enforce credentials.
"""

from __future__ import annotations

from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import Response
from starlette.routing import Route

from minutehand.adapters.providers.linear import wire
from minutehand.adapters.providers.linear.execute import Context, execute
from minutehand.adapters.providers.linear.state import AGENT_ID, LinearWorld
from minutehand.domain.errors import NotServed
from minutehand.ports.clock import Clock
from minutehand.ports.store import Store

PATHS = ("/graphql", "/graphql/", "/GRAPHQL")


class LinearApi:
    def __init__(self, store: Store, clock: Clock) -> None:
        self._world = LinearWorld(store)
        self._clock = clock

    def caller(self, request: Request) -> wire.LinearUser:
        """The user a seeded key names; any other key, or none, is the agent."""
        authorization = request.headers["authorization"] if "authorization" in request.headers else ""
        scheme, _, rest = authorization.strip().partition(" ")
        key = rest.strip() if scheme.lower() == "bearer" else authorization.strip()
        credential = self._world.credential(key) if key else None
        user = self._world.user(credential.user if credential is not None else AGENT_ID)
        if user is None:
            raise LookupError("the linear workspace holds no user for the caller: it was never seeded")
        return user

    async def graphql(self, request: Request) -> Response:
        try:
            sent = wire.graphql_in(await request.body())
            caller = self.caller(request)
            answer = execute(sent, Context(self._world, caller, self._clock.now()))
        except wire.Refusal as refusal:
            return Response(wire.encode(refusal.answer), status_code=refusal.status, media_type=wire.JSON)
        return Response(wire.encode(answer.body), status_code=answer.status, media_type=wire.JSON)

    async def elsewhere(self, request: Request) -> Response:
        raise NotServed(f"{request.method} {request.url.path}: Linear answers only POST /graphql")


def build_app(store: Store, clock: Clock) -> Starlette:
    api = LinearApi(store, clock)
    return Starlette(
        routes=[
            *(Route(path, api.graphql, methods=["POST"]) for path in PATHS),
            *(Route(path, api.elsewhere, methods=["GET", "PUT", "PATCH", "DELETE", "OPTIONS"]) for path in PATHS),
            Route("/{rest:path}", api.elsewhere, methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"]),
        ]
    )
