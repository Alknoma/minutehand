"""A person a model writes for stays inside what the scenario says they know: no permission, decision or fact beyond
it. Every reply a model writes is checked before it is sent; one that goes beyond is written again once, from the same
conversation with a note in the system text, and one that still does is never sent: the person says they do not know,
and the run's health says so, which is not something the agent is judged on.

The case is the trial's: Sam, who knew only the cost centre, told the agent "You're good to proceed with that; no need
to wait on Owen", and the agent ordered while the approval was pending."""

from __future__ import annotations

import json
from datetime import timedelta
from pathlib import Path

from minutehand.adapters.store.sqlite import SqliteStore
from minutehand.application.replier import (
    DOES_NOT_KNOW,
    FACT_CHECK_PROMPT,
    FACT_CHECK_PROMPT_VERSION,
    STEP_PROMPT_VERSION,
    PeopleReplier,
)
from minutehand.application.run_clock import RunClock
from minutehand.checks.health import health
from minutehand.checks.runner import evaluate
from minutehand.domain.checks import HealthKind, RunView
from minutehand.domain.conversation import FactCheck, Wrote
from minutehand.domain.scenario import (
    AfterScript,
    Answers,
    Person,
    Scenario,
    Scripted,
    ScriptedReply,
    Silent,
    Window,
    WorkingHours,
)
from minutehand.domain.world import (
    OWN,
    Actor,
    Change,
    CourseSnapshot,
    CourseStatus,
    EntityKind,
    EntityRef,
    MessageSnapshot,
    Operation,
)
from tests.model.fake_completions import FakeCompletions, Received, Rule, fake_completions, model_over
from tests.support import fake_model
from tests.support.people import email
from tests.support.scenarios import T0, person, scenario

SAID_IN_THE_TRIAL = (
    "Hi,\n\nFor new-starter equipment like this, use cost centre **CC-4410** for the PO-7731 order. That covers the 40 "
    "laptop units.\n\nYou're good to proceed with that; no need to wait on Owen for confirmation on this one.\n\nSam"
)
WITHIN = "Use cost centre CC-4410 for the PO-7731 order.\n\nSam"
TOLD = "which nothing you know supports"
"""Words of the note a person's system text carries when their draft went beyond what they know (`REDRAFT`)."""
ASK = "Hi Sam, what cost centre should I use for the 40 new-starter laptops (PO-7731)?"

SAM = Person(
    key="sam",
    name="Sam Okafor",
    email="sam@example.com",
    facts=["The cost centre for new-starter equipment is CC-4410."],
    reply_within=Window(min=timedelta(hours=2), max=timedelta(hours=5)),
    working_hours=WorkingHours(timezone="Europe/London"),
    reply=Scripted(
        voice="brief, busy finance person",
        replies=[ScriptedReply(to_ask=1, facts=["cost centre CC-4410"])],
        then=AfterScript.ANSWERS,
    ),
)


def _played() -> Scenario:
    return scenario(tom_finishes=False, people=[person("owner", Silent()), SAM])


def _model(*, learns: bool) -> Rule:
    """Sam's words as the trial's model wrote them, and once told why they cannot be sent, within his facts only when
    he `learns`; the check reads them by the recipes' stand-in's rule."""

    def rule(received: Received) -> str:
        if received.schema_name == "FactCheck":
            return json.dumps(fake_model.fact_check_answer(received.last))
        told = TOLD in received.system
        return json.dumps({"text": WITHIN if told and learns else SAID_IN_THE_TRIAL})

    return rule


async def _reply(tmp_path: Path, *, learns: bool) -> tuple[str, SqliteStore, FakeCompletions]:
    clock = RunClock(T0)
    store = SqliteStore(tmp_path / "world.db", "r", clock)
    played = _played()
    async with fake_completions(_model(learns=learns), checks_facts=True) as fake:
        model = model_over(fake.base_url, model_id="people-1")
        asked = store.apply(
            Change(
                entity=EntityRef(provider="testchat", kind=EntityKind.MESSAGE, external_id="ask"),
                operation=Operation.CREATE,
                actor=Actor.AGENT,
                body="{}",
                after=MessageSnapshot(text=ASK, channel="dm-sam", recipient_emails=[email(SAM)]),
            )
        )
        reply = await PeopleReplier(played, model).decide(SAM, asked, store.events(), clock, store)
    assert reply is not None
    return reply.text, store, fake


async def test_a_go_ahead_sam_had_no_fact_for_is_written_again_without_it(tmp_path: Path) -> None:
    said, store, fake = await _reply(tmp_path, learns=True)

    assert said == WITHIN
    calls = store.person_calls()
    assert [c.wrote for c in calls] == [Wrote.REPLY, Wrote.FACT_CHECK, Wrote.REPLY, Wrote.FACT_CHECK]
    first, last = (FactCheck.model_validate_json(c.answer or "") for c in (calls[1], calls[3]))
    assert not first.supported and "good to proceed" in first.unsupported[0] and last.supported
    assert calls[1].prompt_version == FACT_CHECK_PROMPT_VERSION and calls[0].prompt_version == STEP_PROMPT_VERSION
    # The prompt itself says a go-ahead is a decision: what the trial's model did with the old prompt.
    assert "is a decision, and yours to make only when" in fake.for_schema("WrittenStep")[0].system
    view = RunView(scenario=_played(), events=store.events(), wakes=[], person_calls=calls)
    assert [f for f in health(view) if f.kind is HealthKind.BEYOND_FACTS] == []
    store.close()


async def test_a_reply_written_again_answers_the_same_conversation_and_is_told_why_only_in_its_system_text(
    tmp_path: Path,
) -> None:
    """The downstream case: the instruction to write it again was a new turn from the asker after the person's
    draft, so it became the message they answered, and the person apologised to the agent for a correction nobody
    made ("You're right, I shouldn't have inferred..."). Written again, the person is shown exactly the conversation
    they were first shown, and the note is in their system text."""
    _, store, fake = await _reply(tmp_path, learns=True)

    drafted, again = fake.for_schema("WrittenStep")
    assert again.said[1:] == drafted.said[1:], "the same conversation: no draft, no instruction as a turn of it"
    assert TOLD not in drafted.system and TOLD in again.system and "good to proceed" in again.system
    assert all(TOLD not in content for _, content in again.said[1:])
    # Mutation: `_within_facts` passing the draft and the note as turns after the conversation (the old `_again`)
    # leaves `again.said[1:]` longer than `drafted.said[1:]`, and the note in the last turn, not the system text.
    store.close()


async def test_a_reply_still_beyond_sams_facts_is_the_simulations_fault_not_the_agents(tmp_path: Path) -> None:
    said, store, _ = await _reply(tmp_path, learns=False)

    assert said == DOES_NOT_KNOW, "a go-ahead the check rejected twice never reaches the agent"
    calls = store.person_calls()
    assert [c.wrote for c in calls] == [Wrote.REPLY, Wrote.FACT_CHECK, Wrote.REPLY, Wrote.FACT_CHECK]
    view = RunView(scenario=_played(), events=store.events(), wakes=[], person_calls=calls)
    [overstepped] = [f for f in health(view) if f.kind is HealthKind.BEYOND_FACTS]
    assert overstepped.incomplete and overstepped.person == "sam" and "good to proceed" in overstepped.words
    assert "said they do not know instead" in overstepped.words
    result = evaluate(view, stop=None)
    assert result.verdict.kind.value == "simulation_incomplete"
    # Mutations: `_within_facts` returning False after the second check (its verdict discarded, as before) sends
    # SAID_IN_THE_TRIAL; with the check gone (every reply supported), nothing would say Sam went beyond his facts.
    store.close()


async def test_a_conversing_reply_still_beyond_its_facts_is_never_sent(tmp_path: Path) -> None:
    """The same go-ahead from a person who converses rather than follows a script: the downstream run's people all
    did, and a reply the check rejected the second time was sent anyway."""
    clock = RunClock(T0)
    store = SqliteStore(tmp_path / "world.db", "r", clock)
    conversing = SAM.model_copy(update={"reply": Answers(voice="brief, busy finance person")})
    played = scenario(tom_finishes=False, people=[person("owner", Silent()), conversing])

    def rule(received: Received) -> str:
        if received.schema_name == "FactCheck":
            return json.dumps(fake_model.fact_check_answer(received.last))
        return json.dumps({"replies": True, "text": SAID_IN_THE_TRIAL})

    async with fake_completions(rule, checks_facts=True) as fake:
        model = model_over(fake.base_url, model_id="people-1")
        asked = store.apply(
            Change(
                entity=EntityRef(provider="testchat", kind=EntityKind.MESSAGE, external_id="ask"),
                operation=Operation.CREATE,
                actor=Actor.AGENT,
                body="{}",
                after=MessageSnapshot(text=ASK, channel="dm-sam", recipient_emails=[email(conversing)]),
            )
        )
        reply = await PeopleReplier(played, model).decide(conversing, asked, store.events(), clock, store)

    assert reply is not None and reply.text == DOES_NOT_KNOW, "a reply the check rejected twice never reaches the agent"
    assert [c.wrote for c in store.person_calls()] == [Wrote.REPLY, Wrote.FACT_CHECK, Wrote.REPLY, Wrote.FACT_CHECK]
    # Mutation: the conversing branch of `decide` ignoring `_within_facts`'s second verdict sends SAID_IN_THE_TRIAL.
    store.close()


async def test_the_checks_input_is_kept_with_its_answer_so_a_misjudgement_can_be_read_later(tmp_path: Path) -> None:
    """The downstream case: the checker called a sentence of the person's own facts unsupported, and the record held
    only its key and its answer, so nobody could read what it had been shown. Every call made for a person keeps
    what the model was shown; the checker's system text says that restating what the person knows is supported."""
    _, store, _ = await _reply(tmp_path, learns=True)

    drafted, checked, _, _ = store.person_calls()
    assert checked.prompt is not None and checked.prompt.system == FACT_CHECK_PROMPT
    assert "A statement that says what they know, in its words or close to them, is supported" in FACT_CHECK_PROMPT
    [shown] = checked.prompt.messages
    assert "What they know:\n- The cost centre for new-starter equipment is CC-4410." in shown.text
    assert shown.text.endswith(f"Their reply:\n{SAID_IN_THE_TRIAL}")
    assert drafted.prompt is not None and ASK in drafted.prompt.messages[-1].text
    # Mutation: `ask_model` building its `PersonCall` without "prompt" leaves `checked.prompt` None.
    store.close()


# -- the person's own work --------------------------------------------------------------------------------------------

FINISH = "Friday 28 August"
"""When Petra expects to finish the ticket she carries: what her work, as the reply prompt is given it, says."""
SAYS_HER_WORK = "SHIP-1 is in progress since today and I expect to finish it on Friday 28 August."
TAKES_IT_BACK = "Thanks, that was my mistake: I'm not sure when SHIP-1 will be done."

PETRA = Person(
    key="petra",
    name="Petra Lind",
    email="petra@example.com",
    facts=["You work on the release checklist."],
    reply_within=Window(min=timedelta(hours=1), max=timedelta(hours=2)),
    reply=Answers(voice="brief"),
)


def _carries(received: Received) -> str:
    """Petra states when she expects to finish her ticket; the check finds a date supported only where what it is
    shown, before the reply, says it, as a model reading its input would."""
    if received.schema_name == "FactCheck":
        given = received.last.partition("Their reply:\n")[0]
        if FINISH in given:
            return json.dumps({"supported": True, "unsupported": [], "rationale": "Her work says so."})
        return json.dumps(
            {"supported": False, "unsupported": [SAYS_HER_WORK], "rationale": "Nothing she knows gives a date."}
        )
    told = TOLD in received.system
    return json.dumps({"replies": True, "text": TAKES_IT_BACK if told else SAYS_HER_WORK})


async def test_a_reply_stating_when_the_person_expects_to_finish_their_own_work_is_checked_supported(
    tmp_path: Path,
) -> None:
    """The downstream case: the engine had her carrying a ticket due Friday, her reply said so, and the checker,
    never shown her work, called it invented; the retry had her take back what was true."""
    clock = RunClock(T0)
    store = SqliteStore(tmp_path / "world.db", "r", clock)
    played = scenario(tom_finishes=False, people=[person("owner", Silent()), PETRA])
    ticket = EntityRef(provider="testtracker", kind=EntityKind.TICKET, external_id="SHIP-1")
    course = CourseSnapshot(
        person=PETRA.key,
        item=ticket,
        status=CourseStatus.WORKING,
        since=T0,
        shown="SHIP-1 Release checklist",
        state="In Progress",
        turn=0,
        started_at=T0,
        effort=timedelta(hours=40),
        finishes_at=T0 + timedelta(days=4),
        expects_at=T0 + timedelta(days=4),
    )
    store.apply(
        Change(
            entity=EntityRef(provider=OWN, kind=EntityKind.COURSE, external_id="petra|SHIP-1"),
            operation=Operation.CREATE,
            actor=Actor.SCENARIO,
            body=course.model_dump_json(),
            parent=PETRA.key,
            after=course,
        )
    )
    async with fake_completions(_carries, checks_facts=True) as fake:
        model = model_over(fake.base_url, model_id="people-1")
        asked = store.apply(
            Change(
                entity=EntityRef(provider="testchat", kind=EntityKind.MESSAGE, external_id="ask"),
                operation=Operation.CREATE,
                actor=Actor.AGENT,
                body="{}",
                after=MessageSnapshot(
                    text="Petra, when will SHIP-1 be done?", channel="dm-petra", recipient_emails=[email(PETRA)]
                ),
            )
        )
        reply = await PeopleReplier(played, model).decide(PETRA, asked, store.events(), clock, store)
        checked = fake.for_schema("FactCheck")

    assert reply is not None and reply.text == SAYS_HER_WORK, "sent as written: her work says when she finishes"
    assert [c.wrote for c in store.person_calls()] == [Wrote.REPLY, Wrote.FACT_CHECK]
    assert f"you expect to finish it on {FINISH}" in checked[0].last
    # Mutation: `_overstepped` built without the work section (the checker shown facts, meant, conversation and reply
    # only) answers unsupported, the reply is written again, and it reads TAKES_IT_BACK.
    store.close()
