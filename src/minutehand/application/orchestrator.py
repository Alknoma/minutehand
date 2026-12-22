"""The run loop: one scenario, one agent, a set of providers, played forward on the run's clock.

Flow of one wake (docs/design.md): jump the clock to the earliest pending moment, release the agent's sandbox to
it (advanced while held, then let run, when the agent file names a hold), fire what is due there (what reaches the
agent does so through the world: a pushed event, a scheduler's delivery), wait until the sandbox is idle again, then
read what the agent did from the world and schedule what the world owes back: what people do about what waits on
them (`application.people`), and tickets' fates. With a hold the sandbox's clock is held from the moment the wake
settles until the next one begins, so nothing the agent's own timers start runs outside a wake. Nothing is ever asked of the agent.
"""

from __future__ import annotations

import asyncio
import contextlib
import time
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Protocol, runtime_checkable

from minutehand.application import agent_state, due_records, memory
from minutehand.application.checkpoint import (
    CHECKPOINT,
    Checkpoint,
    ExportedState,
    Pending,
    PendingBooking,
    PendingCall,
    PendingDirection,
    PendingHappening,
    PendingMachine,
    PendingRecord,
    PendingService,
    PendingTransition,
    Remembered,
    write_checkpoint,
)
from minutehand.application.dues import Dues
from minutehand.application.inboxes import Inboxes, refuse_clashing, refuse_untakeable, refuse_unusable
from minutehand.application.interruption import Interruption
from minutehand.application.machine import record_machine, run_machine
from minutehand.application.outbound import emulator_uses, outbound_uses
from minutehand.application.people import Booking, People, Ready
from minutehand.application.refusals import AgentFailed, RunRefused
from minutehand.application.run_clock import RunClock
from minutehand.application.sandbox import SandboxClock, SandboxFailed, SandboxReading
from minutehand.application.services import ServiceDesk
from minutehand.application.traffic import Traffic
from minutehand.application.watching import Watcher
from minutehand.checks.runner import RunResult
from minutehand.domain.agent import AgentUnderTest, WakeReason
from minutehand.domain.checks import WakeRecord
from minutehand.domain.clock import Due, DueKind, next_jump
from minutehand.domain.experiment import ReplyAt
from minutehand.domain.people import InboundTarget, PersonMessage
from minutehand.domain.run import RunRecord, StopReason, wake_limit
from minutehand.domain.scenario import (
    DocumentHappening,
    Happening,
    PersonUses,
    ProviderKey,
    Scenario,
    TicketHappening,
)
from minutehand.domain.world import (
    Actor,
    EntityKind,
    EntityRef,
    Operation,
    WorldEvent,
    unpicked,
    written,
)
from minutehand.ports.agent import TakesReplies
from minutehand.ports.clock import Clock
from minutehand.ports.model import Model as LanguageModel
from minutehand.ports.people import Replier
from minutehand.ports.provider import (
    ASGIApp,
    BooksWakes,
    ChangesDocuments,
    ConfirmsDelivery,
    HeldCalls,
    ListensForAgent,
    NotifiesChanges,
    Provider,
    PushesEvents,
    PushesSubscribed,
)
from minutehand.ports.store import Store
from minutehand.ports.telemetry import Telemetry
from minutehand.ports.transitions import HoldsSeeded, TalksToAgent

_NOT_CHANGES = frozenset({Operation.READ, Operation.SEARCH})
_NOT_THE_WORLD = frozenset({EntityKind.MEMORY})
"""The agent's own memory: its writes, but not changes to the world a person could see."""


class OutsideState(Protocol):
    """State the agent keeps outside its memory that the run can see (`AgentUnderTest.own_databases`)."""

    def outside(self) -> list[str]:
        """What is there now, one line each, for a person; empty when nothing is."""
        ...


TAKEN_EVERY = 0.05
"""Seconds between two asks whether the agent has taken a booking's delivery."""

_PRIORITY = [WakeReason.PERSON_REPLIED, WakeReason.DIRECTION, WakeReason.DUE]
"""When one jump fires several things, the wake is recorded under the reason that matters most to the agent."""


class Mounts(Protocol):
    """Whoever serves the providers' APIs to the agent (the proxy). Told once per run, since a fork is a new world:
    from then on the calls it answers are recorded in `world`, and each provider in `apps` answers its hosts. A
    provider the agent calls that is not in `apps` is seeded with `scenario` on its first call."""

    def mount(
        self,
        world: Store,
        clock: Clock,
        apps: Mapping[ProviderKey, ASGIApp],
        *,
        scenario: Scenario,
        holds: HeldCalls | None = None,
    ) -> None:
        """`holds` takes a call that waits on the world (`ports.provider.HeldCalls`) into the run's table; with
        none, such a call is refused, since nothing would move the clock it waits on."""
        ...

    def flush(self) -> None:
        """Record every call still in progress as far as it has gone (a burst on a tunnel it relays unopened, kept
        once it falls quiet): the run is about to be summarised."""
        ...


@runtime_checkable
class HoldsMemory(Protocol):
    """Mounts that also answer the agent's memory (`minutehand.agent.store`): the receiver beside the proxy."""

    def memory_reads(self, wake: int) -> int:
        """The agent's gets and listings of its memory in `wake`, every one, though the log keeps only those that
        could find something new (`application.memory.Reads`)."""
        ...


class Environment(Protocol):
    """What the run stands on besides the agent and Minutehand's own fakes: the external emulators it forwards to.
    Asked after every wake, and when the run ends, whether any has failed under it."""

    def failure(self) -> str | None: ...


class Replay(Protocol):
    """The record answering the agent's model calls in a replay, or in a fork after its checkpoint. Asked after
    every wake, and when the run ends, whether it is frozen and the agent asked something it does not hold: such a
    run stops `REPLAY_PARTED`, whatever the agent did after the refusal."""

    @property
    def frozen(self) -> bool: ...

    @property
    def parted(self) -> str | None: ...


class Scorer(Protocol):
    """Whoever judges a finished run (the checks). Its findings and scorecard end the run's telemetry.
    Async, because a judged check waits on a model."""

    async def score(self, record: RunRecord, world: Store) -> RunResult: ...


@dataclass(frozen=True)
class Services:
    """The providers in a run, and which of the optional ports each one also implements."""

    providers: Sequence[Provider]
    pushes: Mapping[ProviderKey, PushesEvents] = field(default_factory=dict)
    schedulers: Mapping[ProviderKey, BooksWakes] = field(default_factory=dict)

    def __post_init__(self) -> None:
        keys = [p.manifest.key for p in self.providers]
        if len(keys) != len(set(keys)):
            raise RunRefused(f"two providers share a key: {sorted(keys)}")
        known = set(keys)
        for role, mapping in (
            ("pushes", self.pushes),
            ("schedulers", self.schedulers),
        ):
            stray = sorted(set(mapping) - known)
            if stray:
                raise RunRefused(f"{role} names providers that are not in the run: {', '.join(stray)}")
        for provider in self.providers:
            key = provider.manifest.key
            if provider.manifest.pushes_events != (key in self.pushes):
                raise RunRefused(
                    f"provider {key}: manifest pushes_events={provider.manifest.pushes_events} "
                    f"but it is{'' if key in self.pushes else ' not'} given as PushesEvents"
                )
            if provider.manifest.books_wakes != (key in self.schedulers) and not provider.manifest.books_work:
                raise RunRefused(
                    f"provider {key}: manifest books_wakes={provider.manifest.books_wakes} "
                    f"but it is{'' if key in self.schedulers else ' not'} given as BooksWakes"
                )
            if key in self.schedulers and not (provider.manifest.books_wakes or provider.manifest.books_work):
                raise RunRefused(f"provider {key} books neither wakes nor work, and is given as BooksWakes")


class _Holding:
    """`ports.provider.HeldCalls` for the run: each call held until the world can answer it is an entry of the run's
    table (`PendingCall`) at its moment, and how to look at it again."""

    def __init__(self, dues: Dues, clock: Clock) -> None:
        self._dues = dues
        self._clock = clock
        self.looks: dict[str, Callable[[bool], Awaitable[bool]]] = {}
        self._settled: Callable[[], Awaitable[None]] | None = None

    def answering(self, settled: Callable[[], Awaitable[None]]) -> None:
        self._settled = settled

    async def settled(self) -> None:
        """Every call that has reached the world is answered or held."""
        if self._settled is not None:
            await self._settled()

    def hold(self, ref: str, at: datetime, *, ends: bool, look: Callable[[bool], Awaitable[bool]]) -> None:
        self.looks[ref] = look
        due = Due(at=max(at, self._clock.now()), kind=DueKind.CALL, ref=ref)
        self._dues.replace(lambda p: _held(p, ref), PendingCall(due=due, ends=ends))

    def answered(self, ref: str) -> None:
        self.looks.pop(ref, None)
        self._dues.cancel(lambda p: _held(p, ref))

    async def look(self, *, over: bool = False) -> None:
        """Look at every call held, on the world as it now stands: each is answered, or held to its next moment.
        `over`: answer each as the world stands, its wait cut short by the run's end."""
        for ref in list(self.looks):
            if ref in self.looks:
                await self.looks[ref](over)


class _Bookings:
    """`ports.provider.Wakes` for one scheduler provider: its bookings enter the run's pending set."""

    def __init__(self, loop: Orchestrator, provider: ProviderKey) -> None:
        self._loop = loop
        self._provider = provider

    def book(self, due: Due) -> None:
        self._loop.book(self._provider, due)

    def cancel(self, ref: str) -> None:
        self._loop.cancel(self._provider, ref)


class Orchestrator:
    def __init__(
        self,
        *,
        scenario: Scenario,
        agent: AgentUnderTest,
        sandbox: SandboxClock,
        store: Store,
        clock: RunClock,
        services: Services,
        replier: Replier,
        telemetry: Telemetry | None = None,
        mounts: Mounts | None = None,
        scorer: Scorer | None = None,
        signing: Mapping[ProviderKey, str] | None = None,
        parent_run: str | None = None,
        forked_at: int | None = None,
        prior_wakes: Sequence[WakeRecord] = (),
        traffic: Traffic | None = None,
        channels: Mapping[ProviderKey, TakesReplies] | None = None,
        environment: Environment | None = None,
        inboxes: Inboxes | None = None,
        outside: OutsideState | None = None,
        model: LanguageModel | None = None,
        desk: ServiceDesk | None = None,
        pins: Sequence[ReplyAt] = (),
        replay: Replay | None = None,
        start: Callable[[], Awaitable[None]] | None = None,
        agent_state: Path | None = None,
        interruption: Interruption | None = None,
    ) -> None:
        """`agent_state` is the run's folder for the agent's own state, saved at each checkpoint after a wake when
        the agent file names `sandbox.export_state` (`application.agent_state`); `interruption` is a signal asking
        the run to stop, which ends it `INTERRUPTED` (`application.interruption`)."""
        if scenario.services and desk is None:
            raise RunRefused("the scenario declares services, and the run was given no desk to answer them")
        if inboxes is not None:
            reaches = list(inboxes.reaches.values())
            refuse_clashing(reaches, [*(p.manifest.key for p in services.providers), *(channels or {})])
            refuse_untakeable(scenario, reaches)
            refuse_unusable(scenario, reaches)
        if agent.goal is not None and agent.goal.provider not in services.pushes:
            raise RunRefused(
                f"agent {agent.name} takes its goal by message on {agent.goal.provider}, "
                "which is not a provider in the run that pushes events"
            )
        if scenario.goal is not None and agent.goal is None:
            raise RunRefused(
                f"scenario {scenario.name} hands the agent a goal, and agent {agent.name} declares no `goal` provider "
                "its owner sends it on; nothing is handed to an agent any other way"
            )
        _refuse_unlanded_happenings(scenario, agent, services)
        self._scenario = scenario
        self._agent = agent
        self._woken: dict[due_records.Woken, due_records.Woke] = {}
        """The due records the agent was woken for, with the instant each held, the last wake for it and what that
        wake took: read from the log for a fork."""
        self._limit = wake_limit(scenario, agent)
        self._sandbox = sandbox
        self._store = store
        self._clock = clock
        # what the agent verifies against its own clock is stamped from the sandbox's, read as it is sent
        clock.reads_agent(self._agent_now)
        self._services = services
        self._replier = replier
        self._telemetry = telemetry
        self._mounts = mounts
        self._scorer = scorer
        self._signing = dict(signing or {})
        self._parent_run = parent_run
        self._forked_at = forked_at
        self._traffic = traffic
        self._channels = dict(channels or {})
        self._environment = environment
        self._replay = replay
        self._start_agent = start
        self._agent_state = agent_state if agent.sandbox.export_state is not None else None
        self._interruption = interruption
        self._inboxes = inboxes
        self._outside = outside
        self._desk = desk
        self._engine = People(
            scenario,
            transition_ports(services, agent, signing or {}, channels or {}, inboxes, desk, scenario),
            replier,
            model,
            pins,
        )
        self._untaken: list[EntityRef] = []
        self._retried: list[EntityRef] = []
        self._mounted = False
        self._wakes: list[WakeRecord] = list(prior_wakes)
        self._dues = Dues(store, clock, scenario.dispatch)
        self._holding = _Holding(self._dues, clock)
        self._machine_failed: str | None = None
        self._sandbox_owed = 0
        self._read_at = 0
        """The log's head when the due records were last read: a write of one after it is the agent picking it up."""
        self._watcher = Watcher(agent.watches)
        self._failure: str | None = None
        self._seen = 0
        self._calls_seen = 0
        self._people = {p.email: p for p in scenario.people}

    @property
    def people(self) -> People:
        """The run's people engine."""
        return self._engine

    # -- Wakes, for scheduler providers ---------------------------------------------------------------------

    def book(self, provider: ProviderKey, due: Due) -> None:
        self._dues.replace(
            lambda p: isinstance(p, PendingBooking) and p.provider == provider and p.ref == due.ref,
            PendingBooking(
                due=Due(at=due.at, kind=DueKind.AGENT_WAKE, ref=f"booking:{provider}:{due.ref}"),
                provider=provider,
                ref=due.ref,
            ),
        )

    def cancel(self, provider: ProviderKey, ref: str) -> None:
        self._dues.cancel(lambda p: isinstance(p, PendingBooking) and p.provider == provider and p.ref == ref)

    # -- the run ------------------------------------------------------------------------------------------------

    async def run(self) -> RunRecord:
        """A fresh run: seed the world, checkpoint the setup, send START, and play forward."""
        started = time.monotonic()
        self._begin()
        for provider in self._services.providers:
            provider.seed(self._scenario, self._store)
        if self._scenario.memory:
            memory.seed(self._store, self._scenario.memory)
        for i, direction in enumerate(self._scenario.directions):
            self._dues.enter(
                PendingDirection(
                    due=Due(
                        at=self._scenario.starts_at + direction.after, kind=DueKind.DIRECTION, ref=f"direction:{i}"
                    ),
                    text=direction.text,
                )
            )
        for i, command in enumerate(self._scenario.machine):
            self._dues.enter(
                PendingMachine(
                    due=Due(at=self._scenario.starts_at + command.after, kind=DueKind.MACHINE, ref=f"machine:{i}"),
                    command=i,
                )
            )
        for i, at in enumerate(self._scenario.happening_moments()):
            self._dues.enter(
                PendingHappening(
                    due=Due(at=at, kind=DueKind.HAPPENING, ref=f"happening:{i}"),
                    happening=i,
                )
            )
        self._watcher.look()
        self._record_new()
        await self._checkpoint(export=False)  # setup: the agent's sandbox does not exist yet
        return await self._end(await self._played_on(start=True), started)

    async def resume(self, checkpoint: Checkpoint) -> RunRecord:
        """Carry on from a checkpoint in a store that already holds the world up to it (a fork), with the agent's
        sandbox already played back to that checkpoint (`application.restore`): everything pending is as the
        checkpoint holds it, its bookings among them."""
        started = time.monotonic()
        if self._clock.now() != checkpoint.now or self._clock.wake() != checkpoint.wake:
            raise RunRefused(
                f"the clock is at {self._clock.now()} wake {self._clock.wake()}; "
                f"the checkpoint is at {checkpoint.now} wake {checkpoint.wake}"
            )
        self._begin()
        held = len(self._store.replies())
        if held < checkpoint.replies:
            raise RunRefused(f"the checkpoint counts {checkpoint.replies} replies; the store holds {held}")
        # a held call is a connection of the process that played the parent: the fork's agent makes its own calls
        self._dues.resume([p for p in checkpoint.pending if not isinstance(p, PendingCall)])
        self._woken = due_records.woken(self._store, self._agent.due)
        self._untaken = list(checkpoint.untaken)
        self._seen = self._store.head()
        self._watcher.look()
        if self._sandbox.holds:
            # the agent was brought back to the checkpoint, where its parent's clock stood held: so does the fork's
            await self._sandbox.hold()
        return await self._end(await self._played_on(start=checkpoint.wake == 0), started)

    async def _played_on(self, *, start: bool) -> StopReason:
        """The START wake when `start`, then wake after wake until the run stops by itself, or a signal stops it
        (`application.interruption`): the wake in progress is abandoned where it stood, and the newest checkpoint,
        written whole before it began, is where a fork carries the run on."""
        interruption = self._interruption
        if interruption is None:
            return await self._wakes_from(start=start)
        try:
            with interruption.stopping():
                return await self._wakes_from(start=start)
        except asyncio.CancelledError:
            if not interruption.taken():
                raise
            interruption.settled()
        last = max((v.seq for v in self._store.versions(CHECKPOINT)), default=0)
        self._failure = (
            f"stopped by {interruption.received} during wake {self._clock.wake()}, which was abandoned where it stood; "
            f"the last checkpoint, at seq {last}, is where `minutehand fork --at {last}` carries the run on"
        )
        return StopReason.INTERRUPTED

    async def _wakes_from(self, *, start: bool) -> StopReason:
        stop = await self._start() if start else None
        return stop if stop is not None else await self._loop()

    def mount(self) -> None:
        """Serve the run's providers to the agent, over this run's world, from now on: before the agent is
        restored for a fork, so whatever it calls as it starts is recorded in the fork and not its parent."""
        if self._mounts is not None and not self._mounted:
            self._mounts.mount(
                self._store,
                self._clock,
                {
                    provider.manifest.key: provider.app(self._store, self._clock)
                    for provider in self._services.providers
                },
                scenario=self._scenario,
                holds=self._holding,
            )
        self._mounted = True

    def _begin(self) -> None:
        if self._telemetry is not None:
            self._telemetry.run_started(self._store.run_id, self._scenario)
        self.mount()
        for provider in self._services.providers:
            key = provider.manifest.key
            if isinstance(provider, ListensForAgent):
                target = next((t for t in self._agent.inbound if t.provider == key), None)
                provider.listen(target, self._signing[key] if key in self._signing else None)
        self._calls_seen = len(self._store.calls())
        for key, scheduler in self._services.schedulers.items():
            scheduler.bind(_Bookings(self, key))

    async def _end(self, stop: StopReason, started: float) -> RunRecord:
        await self._holding.look(over=True)  # a call still held is answered as the world stands at the run's end
        if self._mounts is not None:
            self._mounts.flush()
        failed = self._environment.failure() if self._environment is not None else None
        if failed is not None:
            # Whatever the agent did after its emulator failed under it, the run is the environment's failure.
            stop, self._failure = StopReason.ENVIRONMENT_FAILED, failed
        parted = self._frozen_parted()
        if parted is not None:
            # Whatever the agent did after the refusal, the run is the replay parting from its record.
            stop, self._failure = StopReason.REPLAY_PARTED, parted
        record = RunRecord(
            run_id=self._store.run_id,
            scenario=self._scenario.name,
            seed=self._scenario.seed,
            parent_run=self._parent_run,
            forked_at=self._forked_at,
            started_at=self._scenario.starts_at,
            ended_at=self._clock.now(),
            wall_seconds=time.monotonic() - started,
            stop=stop,
            failure=self._failure,
            providers=list(dict.fromkeys(c.provider for c in self._store.calls() if c.provider is not None)),
            outbound=outbound_uses(self._store.calls()),
            emulators=emulator_uses(self._store.calls()),
            wakes=self._wakes,
            wake_limit=self._limit,
        )
        result = await self._scorer.score(record, self._store) if self._scorer is not None else None
        if self._telemetry is not None:
            for finding in result.findings if result is not None else []:
                self._telemetry.found(finding)
            self._telemetry.run_ended(record, result.effectiveness if result is not None else None)
        return record

    @property
    def _by_message(self) -> ProviderKey | None:
        goal = self._agent.goal
        return goal.provider if goal is not None else None

    async def _start(self) -> StopReason | None:
        """The START wake: the agent's sandbox is started once the world is seeded, so whatever the agent does on
        starting finds it and is this wake's; its clock is set to the run's before the agent's first instruction; an
        older scenario's owner then sends the goal, as a message.

        With a hold, the start runs unheld (the agent's services need real time to come up, and it passes on the
        sandbox's clock), and the sandbox is then held and the run's clock caught up to it, so the goal is sent at the
        moment the agent's clock reads, never the boot's length behind it; then released for the rest of the wake. A
        fork from setup's checkpoint finds its sandbox held, and is released the same way."""
        wake = self._clock.begin_wake()
        provider = self._by_message

        async def begin() -> None:
            if self._start_agent is not None:
                await self._start_agent()
            await self._sandbox.sync(self._scenario.starts_at)  # born there; brought up to it when behind
            if self._sandbox.holds:
                self._catch_up(await self._sandbox.hold())
                await self._sandbox.release()
            if provider is not None and self._scenario.goal is not None:
                await self._say(provider, self._scenario.goal)

        return await self._wake(wake, WakeReason.START, begin)

    async def _loop(self) -> StopReason:
        deadline = self._scenario.window_end
        ended = StopReason.DEADLINE_PASSED if self._scenario.runs_for is None else StopReason.WINDOW_ENDED
        while True:
            if not self._sandbox.holds:
                # what waits on people now, before the clock moves past what they owe: the agent's clock ran on since
                # the last wake's look. A held one has not moved since that look, and a held agent cannot be called
                await self._look()
            await self._schedule(self._record_new())
            if not await self._settle():
                return StopReason.AGENT_FAILED
            await self._holding.settled()  # a call the agent made is held or answered at this moment, not the next
            self._plan_records()
            items = self._dues.items
            # a call held to the end of its wait changes nothing by being answered empty: with nothing else due,
            # nothing more is
            waiting = any(not (isinstance(p, PendingCall) and p.ends) for p in items)
            jump = next_jump(self._clock.now(), [p.due for p in items]) if waiting else None
            if jump is None:
                await self._run_on_to(deadline)
                # a world-only run whose window was set watched to its end, however quiet the end was
                quiet_to_the_end = self._scenario.runs_for is not None and not self._scenario.is_task
                return StopReason.WINDOW_ENDED if quiet_to_the_end else StopReason.NOTHING_PENDING
            if deadline is not None and jump.now > deadline:
                await self._run_on_to(deadline)
                return ended
            await self._jump(jump.now)
            dispatched = self._dues.dispatch(jump.firing)
            for item in dispatched.delivered:
                if isinstance(item, PendingRecord):
                    self._woken |= due_records.woken_by(item, self._clock.now())
            for item in dispatched.finished:
                # a dropped occurrence of a booking is over undelivered: the schedule books its next, or completes
                await self._services.schedulers[item.provider].advance_booking(item.ref, self._store, self._clock)
            fired = dispatched.delivered
            if not await self._machine([p for p in fired if isinstance(p, PendingMachine)]):
                self._failure = self._machine_failed
                return StopReason.ENVIRONMENT_FAILED
            fired = await self._ready([p for p in fired if not isinstance(p, PendingMachine)])
            if not fired:
                continue
            if all(self._unheard(p) for p in fired):
                await self._keep_up()
                await self._fire(fired)
                watched = self._watched(fired)
                if not watched:
                    continue

                async def notify(watched: list[NotifiesChanges] = watched) -> None:
                    await self._release()
                    await self._notify(watched)

                stop = await self._wake(self._clock.begin_wake(), WakeReason.DUE, notify)
                if stop is not None:
                    return stop
                continue
            wake = self._clock.begin_wake()

            async def fire(due: list[Pending] = fired) -> None:
                await self._release()
                await self._fire(due)
                await self._notify(self._watched(due))
                await self._taken(due)
                await self._picked_up(due)

            stop = await self._wake(wake, self._reason(fired), fire)
            if stop is not None:
                return stop

    async def _agent_now(self) -> datetime:
        """The sandbox's clock, read now: the agent's own (`ports.clock.Clock.agent_now`)."""
        return (await self._sandbox.read()).now()

    async def _jump(self, to: datetime) -> None:
        """Move the run's clock. The agent's sandbox is owed the same step, released (`_release`) once the wake it
        may start has begun, so what the agent's timers do is that wake's."""
        was = self._clock.now()
        self._clock.jump(to)
        if to > was:
            self._sandbox_owed += int((to - was).total_seconds() * 1e9)

    async def _advance(self) -> None:
        """Move the sandbox's clock by what the run's has moved since, so the two agree again."""
        if self._sandbox_owed > 0:
            owed, self._sandbox_owed = self._sandbox_owed, 0
            await self._sandbox.advance(owed)

    async def _release(self) -> None:
        """A wake begins: the sandbox's clock is moved to the run's, and, held, let run. Advanced while still held, so
        every timer of the agent's the step passes fires at the wake's moment, inside it."""
        await self._advance()
        if self._sandbox.holds:
            await self._sandbox.release()

    async def _keep_up(self) -> None:
        """The run's clock moved and no wake begins: a sandbox without a hold is moved with it at once, its clock
        running between wakes anyway; a held one keeps the step owed until the next wake begins, since a step taken
        now would fire the agent's timers it passes in no wake."""
        if not self._sandbox.holds:
            await self._advance()

    async def _hold(self) -> None:
        """The wake has settled, its inboxes read: with a hold, the sandbox's clock is held until the next wake
        begins, before the run plays the people, checkpoints or saves the agent's state, so no timer of the agent's
        starts work meanwhile. From here to the next wake nothing calls the agent: held, it cannot answer. The run's
        clock catches up at the next settle (`_settle`), as without a hold."""
        if self._sandbox.holds:
            await self._sandbox.hold()

    def _catch_up(self, found: SandboxReading) -> None:
        """Real time passed in the sandbox while the agent worked, and its clock ran on with it; the run's clock
        catches up, so it never stands behind the agent's: the agent's own clock is the run's."""
        at = found.now()
        if at > self._clock.now():
            self._clock.jump(at)

    async def _settle(self) -> bool:
        """Wait until the sandbox is idle and nothing of the agent's is in flight, before the clock moves on, and
        bring the run's clock up to the sandbox's. No deadline a task there waits for is a wake: what the agent
        comes back to by itself it books with a scheduler, in the table. False when it never fell idle.

        With a hold the clock has stood held since the wake settled, so no timer of the agent's started work since
        and this finds it idle at once: kept as the check that nothing did."""
        try:
            await self._keep_up()  # the sandbox's clock must be the run's before it is read, unless it is held
            found = await self._sandbox.settle(self._traffic)
        except SandboxFailed as e:
            self._failure = str(e)
            return False
        if found is None:
            self._failure = "the agent's sandbox did not fall idle within its settle limit"
            return False
        self._catch_up(found)
        return True

    def _plan_records(self) -> None:
        """The agent's due records, read from its memory as it stands now, at this decision and never an earlier
        one: the earliest it has not been woken for at its instant enters the table in place of the one read
        before, and none leaves none there."""
        if not self._agent.due:
            return
        self._read_at = self._store.head()
        found = due_records.read(self._store, self._agent.due)
        self._woken = due_records.ended(self._woken, found)
        nxt = due_records.next_due(found, self._agent.due, self._woken, self._clock.now())
        self._dues.replace(lambda p: isinstance(p, PendingRecord), nxt)

    async def _run_on_to(self, deadline: datetime | None) -> None:
        """The world does not stop when the agent goes quiet: with nothing more due before it, the clock runs on to
        the end of the scenario's window (or an older scenario's deadline), and a checkpoint there records the moment
        the run reached. Without it a run would end where the agent stopped, and a wait it abandoned would never be
        seen to expire."""
        if deadline is None or self._clock.now() >= deadline:
            return
        await self._jump(deadline)
        await self._keep_up()  # a held sandbox stays where its last wake left it: no wake follows to take the step
        await self._checkpoint()

    async def _fire(self, fired: list[Pending]) -> None:
        """Change the world for what is due, in a fixed order: people's moves on what is pending on them (an answer
        to a message among them), a declared service's own moves, tickets, then what people do unprompted, then
        directions sent by message, then bookings."""
        for item in fired:
            if isinstance(item, PendingTransition):
                await self._move(item.pending)
        for item in fired:
            if isinstance(item, PendingService):
                assert self._desk is not None
                await self._desk.fire(item, self._store, self._clock)
        for item in fired:
            if isinstance(item, PendingHappening):
                await self._happen(self._scenario.happenings[item.happening])
        by_message = self._by_message
        for item in fired:
            if isinstance(item, PendingDirection) and by_message is not None:
                await self._say(by_message, item.text)
        for item in fired:
            if isinstance(item, PendingBooking):
                scheduler = self._services.schedulers[item.provider]
                if item.deliver:
                    await scheduler.deliver_booking(item.ref, self._store, self._clock)
                if item.advance:
                    await scheduler.advance_booking(item.ref, self._store, self._clock)
        # the world as it now stands may answer a call held on it: one whose moment came, or one what fired brought
        # what it waits for (a delivery to the queue it polls)
        await self._holding.look()

    async def _machine(self, due: list[PendingMachine]) -> bool:
        """Run what the scenario does to the agent's machine at this moment, before anything else due then, and
        record each. A change to the machine wakes nobody: the agent finds it when it next looks. False when one
        failed, which stops the run as the environment's failure, before anyone is woken."""
        for item in due:
            command = self._scenario.machine[item.command]
            ran = await run_machine(command, self._clock.now())
            record_machine(self._store, item.command, ran)
            self._watcher.record(self._store, Actor.SCENARIO)
            if ran.exit_code != 0:
                self._machine_failed = (
                    f"the scenario's machine command {command.said!r} exited {ran.exit_code}: "
                    f"{ran.output.strip()[-300:]}"
                )
                return False
        return True

    async def _happen(self, happening: Happening) -> None:
        """What a person does by themselves: a ticket happening is a transition through the ticket's provider, as any
        person's move is (`People.happen`); a document happening lands through the document provider's
        `ChangesDocuments`, a messaging happening is pushed through `PushesEvents`, and a use is a call to the
        agent's own product through the inbox that declares it."""
        if isinstance(happening, PersonUses):
            assert self._inboxes is not None  # refused at the start when no inbox declares it
            await self._inboxes.use(happening, self._store, self._clock)
            return
        if isinstance(happening, TicketHappening):
            await self._engine.happen(happening, self._store, self._clock)
            return
        if isinstance(happening, DocumentHappening):
            provider = self._scenario.happening_document(happening).provider
            self._changes(provider).change(happening, self._scenario, self._store, self._clock)
            return
        await self._pushes(happening.provider).happen(
            happening,
            self._inbound(happening.provider),
            self._store,
            self._clock,
            secret=self._secret(happening.provider),
        )

    async def _taken(self, fired: list[Pending]) -> None:
        """Wait until the agent has taken each booking just delivered from its own queue, when the scheduler can
        tell, or the agent file's `take_limit` passes: a sandbox idle before its poll has run would otherwise be
        moved past the wake its booking was for."""
        bookings = [p for p in fired if isinstance(p, PendingBooking)]
        if not bookings:
            return
        give_up = time.monotonic() + self._agent.take_limit.total_seconds()
        for booking in bookings:
            scheduler = self._services.schedulers[booking.provider]
            if not isinstance(scheduler, ConfirmsDelivery):
                continue
            while not scheduler.taken(booking.ref, self._store) and time.monotonic() < give_up:
                await asyncio.sleep(TAKEN_EVERY)

    async def _picked_up(self, fired: list[Pending]) -> None:
        """Wait until the agent has picked up the due records just reached, one of each declaration's: a newer write
        of it in the run's store than the decision read (`domain.world.written`), whatever it holds. Its poller looks
        on its own timer, which the run cannot read and must not guess, while the sandbox's clock runs on at real
        speed: a sandbox idle before that look is not done, and a wake ended there leaves the poller's whole cycle to
        run after it, in none. Once the sandbox's clock has run one `poll` past the wake's moment with nothing of a
        declaration written, the wake goes on to settle all the same, and the check `due_records` says what was not
        picked up. A sandbox whose clock does not reach that within `settle_limit` more of real time is refused: its
        clock is not running."""
        records = [r for p in fired if isinstance(p, PendingRecord) for r in p.records]
        if not records:
            return
        began = self._clock.now()
        due = self._agent.due
        longest = max(due[r.source].poll for r in records) + self._sandbox.settle_limit
        give_up = time.monotonic() + longest.total_seconds()
        while True:
            wrote = self._store.events(since=self._read_at, kinds=[EntityKind.MEMORY], actors=[Actor.AGENT])
            left = unpicked(records, written(wrote))
            if not left:
                return
            now = (await self._sandbox.read()).now()
            if all(now >= began + due[r.source].poll for r in left):
                return
            if time.monotonic() >= give_up:
                raise SandboxFailed(
                    f"the agent's sandbox clock read {now.isoformat()} {longest.total_seconds():g} s after wake "
                    f"{self._clock.wake()} began at {began.isoformat()}, short of one poll on: it is not running"
                )
            await asyncio.sleep(self._sandbox.quiet.total_seconds())

    async def _ready(self, fired: list[Pending]) -> list[Pending]:
        """What is due, without each person's move that is not ready to land (`People.ready`): an answer that, read
        now, needs none is passed and nobody hears of it; one a model failed to write is owed still, and booked again
        once the next wake has been played."""
        ready: list[Pending] = []
        for item in fired:
            if isinstance(item, PendingTransition):
                readied = await self._engine.ready(item.pending, self._store, self._clock)
                if readied is Ready.FAILED and item.pending not in self._untaken:
                    self._untaken.append(item.pending)
                if readied is not Ready.READY:
                    continue
            ready.append(item)
        return ready

    async def _move(self, pending: EntityRef) -> None:
        """A person acts on an item pending on them; a move whose words a model failed to write is owed still, and
        tried again on the run's next turn."""
        acted = await self._engine.act(pending, self._store, self._clock)
        if acted.failure is not None and pending not in self._untaken:
            self._untaken.append(pending)

    def _unheard(self, pending: Pending) -> bool:
        """Something due the agent is not told of as it lands: a happening on a ticket or a document, which the
        agent finds on its next read (a document's provider may then tell a watching agent, `_watched`), and a
        person's move that the service tells the agent nothing of (`heard_of`): an email back, an answer to an
        invitation on a calendar nobody watches, a ticket moved. A messaging happening is pushed to the agent, and
        that push is a wake, as a pushed answer is, and so is the service's own notice of an answer that landed; on a
        service that sends an app only what it subscribes to (`PushesSubscribed`), only when it is sent at all."""
        if isinstance(pending, PendingTransition):
            return not self._engine.heard_of(pending.pending, self._store, self._clock)
        if isinstance(pending, PendingService):
            assert self._desk is not None
            return not self._desk.heard(pending, self._store)
        if isinstance(pending, PendingCall):
            return pending.ends  # answered empty at the end of its wait; sooner, it is answered with what came
        if not isinstance(pending, PendingHappening):
            return False
        happening = self._scenario.happenings[pending.happening]
        if isinstance(happening, TicketHappening | DocumentHappening):
            return True
        if isinstance(happening, PersonUses) or happening.provider not in self._services.pushes:
            return False
        pushes = self._services.pushes[happening.provider]
        if isinstance(pushes, PushesSubscribed):
            return not pushes.hears(happening, self._inbound(happening.provider), self._store)
        return False

    def _reason(self, fired: list[Pending]) -> WakeReason:
        """The reason the wake is recorded under: what reached the agent, the one that matters most first."""
        reasons: set[WakeReason] = set()
        for item in fired:
            if isinstance(item, PendingHappening | PendingTransition | PendingService) and not self._unheard(item):
                reasons.add(WakeReason.PERSON_REPLIED)
            elif isinstance(item, PendingDirection):
                reasons.add(WakeReason.DIRECTION)
        return next((r for r in _PRIORITY if r in reasons), WakeReason.DUE)

    async def _wake(self, wake: int, reason: WakeReason, fire: Callable[[], Awaitable[None]]) -> StopReason | None:
        """Change the world for what is due, wait until the agent's sandbox is idle again, read what the agent did,
        and checkpoint. An agent that refuses a pushed event fails the wake. The store keeps the real moments the
        wake began and, after its checkpoint, ended: the agent's spans are placed in the wake whose window holds
        their start, however late they arrive."""
        self._store.wake_began(wake)
        try:
            stop = await self._played(wake, reason, fire)
        finally:
            self._store.wake_ended(wake)
        if self._environment is not None and self._environment.failure() is not None:
            return StopReason.ENVIRONMENT_FAILED
        if self._frozen_parted() is not None:
            return StopReason.REPLAY_PARTED
        return stop

    def _frozen_parted(self) -> str | None:
        """Where a frozen replay parted from its record; None for a live run, a replay that goes live, or one
        still answered from the record."""
        if self._replay is None or not self._replay.frozen:
            return None
        return self._replay.parted

    async def _played(self, wake: int, reason: WakeReason, fire: Callable[[], Awaitable[None]]) -> StopReason | None:
        if self._telemetry is not None:
            self._telemetry.wake_started(wake, reason, self._clock.now())
        failed = False
        try:
            await fire()
            await self._settled()
            if self._inboxes is not None:
                # Minutehand calls the agent only while its clock runs: a held agent cannot answer (its servers
                # need timers even to read), so the inboxes are read here, inside the wake, and whatever the reads
                # set the agent doing is this wake's too
                await self._look()
                await self._settled()
            await self._hold()
        except AgentFailed as e:
            failed = True
            self._failure = str(e)
        if not failed:
            self._watcher.record(self._store, Actor.AGENT)
        new = self._record_new()
        if not failed:
            await self._schedule(new, retry=True)
        mine = [e for e in new if e.wake == wake and e.actor is Actor.AGENT]
        world_changes = sum(1 for e in mine if e.operation not in _NOT_CHANGES and e.entity.kind not in _NOT_THE_WORLD)
        memory_writes = sum(1 for e in mine if e.entity.kind is EntityKind.MEMORY and e.operation not in _NOT_CHANGES)
        self._wakes.append(
            WakeRecord(
                index=wake,
                sim_time=self._clock.now(),
                reason=reason.value,
                world_changes=world_changes,
                memory_reads=self._memory_reads(),
                memory_writes=memory_writes,
            )
        )
        if self._telemetry is not None:
            self._telemetry.wake_ended(wake)
        if failed:
            return StopReason.AGENT_FAILED
        await self._checkpoint()
        if len(self._wakes) >= self._limit.wakes:
            return StopReason.WAKE_LIMIT
        return None

    async def _settled(self) -> None:
        """The wake's work is over: its sandbox idle (`SandboxClock.settle`), or the wake failed."""
        if await self._sandbox.settle(self._traffic) is None:
            raise AgentFailed("the agent's sandbox did not fall idle within its settle limit")

    def _record_new(self) -> list[WorldEvent]:
        new = self._store.events(since=self._seen)
        if new:
            self._seen = new[-1].seq
        if self._telemetry is not None:
            for event in new:
                self._telemetry.recorded(event)
            calls = self._store.calls()
            for call in calls[self._calls_seen :]:
                if call.exchange.captured is not None:
                    self._telemetry.captured(call)
            self._calls_seen = len(calls)
        return new

    async def _schedule(self, new: list[WorldEvent], *, retry: bool = False) -> None:
        """What the world owes back for what the agent just did: a declared service's own moves, what people do about
        what waits on them now (the people engine's), and the fates of its tickets.

        A person answers a message as it reads when the engine looks at the end of the wake: an agent that posts a
        placeholder and edits it into its question in the same wake is answered about the question, once, and never
        about the placeholder. An edit in a later wake that changes what an ask says is put to the person again
        unless they have already answered it: an answer still on its way is planned afresh on the new text."""
        if self._desk is not None:
            for event in new:
                for owed in self._desk.bookings(event, self._store):
                    self._dues.enter(owed)
        await self._transitions(retry=retry)

    async def _transitions(self, *, retry: bool) -> None:
        """What waits on people, looked at now: each new item booked at its person's moment, each one whose moment
        moved (a follow-up, an edit) booked again, each gone undone taken out of the table, and each move a model
        failed to write booked again now: once, and again only after a wake (`retry`), so a model that stays down
        does not hold the clock still."""
        if retry:
            self._retried = []
        untaken = [p for p in self._untaken if p not in self._retried]
        self._untaken = [p for p in self._untaken if p in self._retried]
        if untaken:
            self._retried += untaken
            for pending in untaken:
                conversation = self._engine.pending(pending, self._store).conversation
                self._dues.enter(
                    PendingTransition(
                        due=Due(
                            at=self._clock.now(),
                            kind=DueKind.PERSON_REPLY if conversation else DueKind.TRANSITION,
                            ref=f"transition:{pending.external_id}",
                        ),
                        pending=pending,
                    )
                )
        looked = await self._engine.look(self._store, self._clock)
        for gone in looked.gone:
            self._dues.cancel(lambda p, gone=gone: isinstance(p, PendingTransition) and p.pending == gone)
        for moved in looked.moved:
            self._dues.cancel(lambda p, moved=moved: isinstance(p, PendingTransition) and p.pending == moved.pending)
        for booked in [*looked.booked, *looked.moved]:
            due = booked_due(booked, self._clock.now())
            if due is not None:
                self._dues.enter(due, drawn=booked.drawn)

    async def _look(self) -> None:
        """Read every inbox in the agent's own product as each person: an item seen first is the agent asking them,
        and the engine plans its answer when the new events are scheduled; one gone undecided is no longer theirs to
        answer, and whatever they had planned for it never reaches anyone."""
        if self._inboxes is not None:
            await self._inboxes.look(self._store, self._clock)

    async def _say(self, provider: ProviderKey, text: str) -> None:
        """An older scenario's owner messages the agent: its goal, or a direction."""
        sender = self._scenario.acting(None, "who sends the scenario's goal and directions (owner)")
        message = PersonMessage(person=sender, text=text, at=self._clock.now())
        await self._pushes(provider).say(
            message, self._inbound(provider), self._store, self._clock, secret=self._secret(provider)
        )

    async def _checkpoint(self, *, export: bool = True) -> None:
        """Write a checkpoint, with the agent's own state saved first when the agent file says how and `export`
        (every checkpoint after a wake, while the sandbox is idle): the seq is the log's to give, so what was saved
        is named for it once the checkpoint is written (`application.agent_state`). A signal that arrives meanwhile
        waits until both are done, so the newest checkpoint is whole (`Interruption.held`)."""
        with self._interruption.held() if self._interruption is not None else contextlib.nullcontext():
            folder = self._agent_state if export else None
            exported = (
                await agent_state.save(self._sandbox, folder, self._store, self._traffic, self._memory_reads)
                if folder is not None
                else None
            )
            seq = write_checkpoint(
                self._store,
                Checkpoint(
                    wake=self._clock.wake(),
                    now=self._clock.now(),
                    replies=len(self._store.replies()),
                    untaken=self._untaken,
                    pending=self._dues.items,
                    agent=self._remembered(exported),
                ),
            )
            if folder is not None and exported is not None and exported.saved:
                agent_state.keep(folder, seq)
            self._record_new()

    def _memory_reads(self) -> int:
        """The agent's reads of its memory in the wake in progress, every one, when the mounts answer them."""
        return self._mounts.memory_reads(self._clock.wake()) if isinstance(self._mounts, HoldsMemory) else 0

    def _remembered(self, exported: ExportedState | None) -> Remembered:
        """The agent's state at this moment as the run holds it: its memory, what the run can see of state it
        keeps elsewhere, and whether its own state was saved here."""
        return Remembered(
            memory=memory.store_digest(self._store),
            outside=self._outside.outside() if self._outside is not None else [],
            exported=exported,
        )

    # -- lookups that refuse loudly -------------------------------------------------------------------------

    def _pushes(self, provider: ProviderKey) -> PushesEvents:
        if provider not in self._services.pushes:
            raise RunRefused(f"a person owes a reply on {provider}, which pushes no events to the agent")
        return self._services.pushes[provider]

    def _inbound(self, provider: ProviderKey) -> InboundTarget:
        target = next((t for t in self._agent.inbound if t.provider == provider), None)
        if target is None:
            raise RunRefused(f"agent {self._agent.name} declares no inbound target for {provider}")
        return target

    def _secret(self, provider: ProviderKey) -> str:
        if provider not in self._signing:
            raise RunRefused(f"no signing secret was resolved for the agent's inbound target on {provider}")
        return self._signing[provider]

    def _changes(self, provider: ProviderKey) -> ChangesDocuments:
        found = next((p for p in self._services.providers if p.manifest.key == provider), None)
        if not isinstance(found, ChangesDocuments):
            raise RunRefused(f"a happening changes a seeded {provider} document, and {provider} cannot change one")
        return found

    def _watched(self, fired: list[Pending]) -> list[NotifiesChanges]:
        """The providers a document happening just landed in whose agent asked to be told of changes: telling it is
        a wake, as a pushed event is. A change nobody watches is found on the agent's next read, as a ticket's is."""
        happenings = [self._scenario.happenings[p.happening] for p in fired if isinstance(p, PendingHappening)]
        providers = {self._scenario.happening_provider(h) for h in happenings if isinstance(h, DocumentHappening)}
        found = [p for p in self._services.providers if p.manifest.key in providers]
        return [p for p in found if isinstance(p, NotifiesChanges) and p.watched(self._store, self._clock)]

    async def _notify(self, watched: list[NotifiesChanges]) -> None:
        for changer in watched:
            await changer.notify(self._store, self._clock)


def acting(provider: object) -> object:
    """What people act through on `provider`: itself, or, for one that pushes their answers to an agent, its
    transitions as they would be taken for any agent (`TalksToAgent`)."""
    return provider.talking(None, None) if isinstance(provider, TalksToAgent) else provider


def booked_due(booked: Booking, now: datetime) -> PendingTransition | None:
    """What the run owes for a person's booked move: due at its moment, or at once when that is past; as a reply when
    it answers an ask in words. None when they never act on it."""
    if booked.at is None:
        return None
    return PendingTransition(
        due=Due(
            at=max(booked.at, now),
            kind=DueKind.PERSON_REPLY if booked.conversation else DueKind.TRANSITION,
            ref=f"transition:{booked.pending.external_id}",
        ),
        pending=booked.pending,
    )


def transition_ports(
    services: Services,
    agent: AgentUnderTest,
    signing: Mapping[ProviderKey, str],
    channels: Mapping[ProviderKey, TakesReplies],
    inboxes: Inboxes | None,
    desk: ServiceDesk | None,
    scenario: Scenario,
) -> dict[ProviderKey, object]:
    """Every provider of the run people act through (`ports.transitions`), by key: each provider in the run, one
    that pushes answers to the agent bound to its inbound target and signing secret (`TalksToAgent`); each of the
    agent's captured channels; each inbox of its own product; each declared service."""
    ports: dict[ProviderKey, object] = {}
    for provider in services.providers:
        key = provider.manifest.key
        if isinstance(provider, TalksToAgent):
            target = next((t for t in agent.inbound if t.provider == key), None)
            ports[key] = provider.talking(target, signing[key] if key in signing else None)
        else:
            ports[key] = provider
    ports.update(channels)
    if inboxes is not None:
        for key in inboxes.reaches:
            ports[key] = inboxes
    if desk is not None:
        for service in scenario.services:
            ports[service.key] = desk.provider(service.key)
    return ports


def _refuse_unlanded_happenings(scenario: Scenario, agent: AgentUnderTest, services: Services) -> None:
    """Every happening lands through a port its provider has, checked before anything is seeded: a ticket happening
    needs the ticket's provider in the run holding seeded tickets (`HoldsSeeded`), a document happening the document's provider
    implementing `ChangesDocuments`; a messaging happening needs its provider
    pushing events and the agent declaring an inbound target for it; a use needs the agent file to declare the inbox
    it names (what that inbox offers is `refuse_unusable`'s)."""
    for n, happening in enumerate(scenario.happenings, start=1):
        provider = scenario.happening_provider(happening)
        found = next((p for p in services.providers if p.manifest.key == provider), None)
        if isinstance(happening, TicketHappening):
            if isinstance(acting(found), HoldsSeeded):
                continue
            why = "is not in this run" if found is None else "has no tickets a person can act on"
            what = f"{happening.person} {happening.action.kind} the seeded ticket {happening.ticket!r}"
        elif isinstance(happening, DocumentHappening):
            if isinstance(found, ChangesDocuments):
                continue
            why = "is not in this run" if found is None else "has no documents a person can change"
            what = f"{happening.person} {happening.action.kind} the seeded document {happening.document!r}"
        elif isinstance(happening, PersonUses):
            if any(i.name == happening.inbox for i in agent.inboxes):
                continue
            why = f"is no inbox agent {agent.name} declares"
            what = f"{happening.person} uses {happening.use!r}"
        else:
            if provider not in services.pushes:
                why = "pushes no events to the agent"
            elif not any(t.provider == provider for t in agent.inbound):
                why = f"is no inbound target of agent {agent.name}"
            else:
                continue
            what = f"{happening.person} {happening.kind}"
        raise RunRefused(f"happening {n} ({what}) lands on {provider}, which {why}")


def _held(pending: Pending, ref: str) -> bool:
    return isinstance(pending, PendingCall) and pending.due.ref == ref


async def run_scenario(
    *,
    scenario: Scenario,
    agent: AgentUnderTest,
    sandbox: SandboxClock,
    store: Store,
    clock: RunClock,
    services: Services,
    replier: Replier,
    telemetry: Telemetry | None = None,
    mounts: Mounts | None = None,
    scorer: Scorer | None = None,
    signing: Mapping[ProviderKey, str] | None = None,
    traffic: Traffic | None = None,
    channels: Mapping[ProviderKey, TakesReplies] | None = None,
    environment: Environment | None = None,
    inboxes: Inboxes | None = None,
    outside: OutsideState | None = None,
    model: LanguageModel | None = None,
    desk: ServiceDesk | None = None,
    replay: Replay | None = None,
    start: Callable[[], Awaitable[None]] | None = None,
    agent_state: Path | None = None,
    interruption: Interruption | None = None,
) -> RunRecord:
    """Run one scenario from its start. `start` starts the agent's program (its sandbox), once the world is seeded.
    `signing` holds the secret each provider signs its pushed events with;
    `traffic` sees the agent's outbound calls, which the sandbox needs to fall idle;
    `channels` delivers people's answers to the agent's captured sends; `outside` says what the agent keeps
    beside its memory at each checkpoint; `replay` is the record answering the agent's model calls, when this is a
    replay of a finished run; `agent_state` is where the agent's own state is saved at each checkpoint after a wake;
    `interruption` is a signal that ends the run `INTERRUPTED`, kept like any other."""
    if clock.now() != scenario.starts_at or clock.wake() != 0:
        raise RunRefused(f"the clock must start at the scenario's start ({scenario.starts_at}), wake 0")
    return await Orchestrator(
        scenario=scenario,
        agent=agent,
        sandbox=sandbox,
        store=store,
        clock=clock,
        services=services,
        replier=replier,
        telemetry=telemetry,
        mounts=mounts,
        scorer=scorer,
        signing=signing,
        traffic=traffic,
        channels=channels,
        environment=environment,
        inboxes=inboxes,
        outside=outside,
        model=model,
        desk=desk,
        replay=replay,
        start=start,
        agent_state=agent_state,
        interruption=interruption,
    ).run()
