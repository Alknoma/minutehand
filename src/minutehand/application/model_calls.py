"""The agent's side of a world event: the spans of the trace its call came from, and the model call that led to it.

An intercepted call that carried a W3C `traceparent` names the agent's span that made it. The join reads, from
the spans the run received, that span, its ancestors up to the root, and every span of the trace that
OpenTelemetry's GenAI conventions mark as generative AI (an attribute under `gen_ai.`). Of those, the model
call that led to the event is the last one to END before the calling span started (or, when that span never
arrived, before the event was written): a model answers, then the agent acts on the answer.

An event whose call carried no traceparent, or whose trace holds no model call, is joined BY CONTENT when it can
be (`by_content`): a message whose text, trimmed of whitespace at both ends and at least `CONTENT_LEAST`
characters long, appears verbatim in what a model call of the same wake answered (its output messages, or any
string inside them once they are read as JSON, however deep), the call having ended before the event was written,
real time; of several such, the last to end. Nothing is normalised beyond that trim and no likeness is scored: a
text the model wrote and the agent sent unchanged is matched, a text the agent changed by one character is not.
`JoinedBy.CONTENT` says so.

Otherwise it is joined by WAKE: the last model call of the same wake that ended before the event, a call recorded
on the wire counting only when it was kept before the event's seq. That is the nearest preceding call, not a
proven cause, and `JoinedBy.WAKE` says so.

One call, one span (`agent_model_calls`). An agent that exports its own telemetry while its model calls are recorded
on the wire (the default) leaves two spans of every call: the one it exported and the one the proxy kept. Its HTTP
calls to the model need carry no `traceparent`, and then the two share no trace or span id, so they are paired by what
both read from the same answer: the run, the model, and the input and output token counts. The agent's own span is
the call; the wire span paired with it (its twin) is dropped from every count, cost and join. Pairing is one to one,
in the order the wire spans started, so two calls that happen to report the same model and tokens are two calls when
both were exported, and a wire span left without an exported twin (an agent that exports some calls and not others)
still counts. A span that reports no model or no token count is never anyone's twin. Measured on a downstream run that
both exported and recorded: 6,979 of its 6,979 exported model calls had a wire span with the same model and input and
output tokens, and no shared id.
"""

from __future__ import annotations

import json
from collections import Counter
from collections.abc import Sequence
from datetime import datetime
from enum import StrEnum

from pydantic import AwareDatetime, Field

from minutehand.domain.checks import WakeModelCalls
from minutehand.domain.scenario import Model
from minutehand.domain.telemetry import AttributeValue, IntValue, SpanSource, SpanStatus, StoredSpan, StringValue
from minutehand.domain.world import MessageSnapshot, WorldEvent
from minutehand.ports.store import Store

GENAI = "gen_ai."
MODEL_OPERATIONS = frozenset({"chat", "text_completion", "generate_content"})
"""`gen_ai.operation.name` values that are a call to a model; `invoke_agent` and `execute_tool` are not."""


class JoinedBy(StrEnum):
    TRACE = "trace"  # the event's call carried a traceparent, and the model call is in that trace
    CONTENT = "content"  # no trace link: a model call of the same wake answered the message's text verbatim
    WAKE = "wake"  # the last model call in the same wake before the event: nearest, not proven


CONTENT_LEAST = 20
"""The shortest message text joined by content: shorter ones ("ok", "Thanks!") a model may answer anywhere."""


class ModelCall(Model):
    """What a model was asked and what it answered, as the span of the call carries it."""

    trace_id: str
    span_id: str
    name: str
    source: SpanSource = Field(description="received: the agent exported it; wire: Minutehand recorded it")
    wake: int = Field(description="The wake it arrived in")
    started: AwareDatetime = Field(description="Real time")
    ended: AwareDatetime = Field(description="Real time")
    model: str | None = Field(description="gen_ai.response.model, else gen_ai.request.model")
    system: str | None = Field(description="gen_ai.provider.name, else gen_ai.system")
    system_instructions: str | None = None
    input_messages: str | None = Field(description="gen_ai.input.messages as the span carries it, usually JSON")
    output_messages: str | None = Field(description="gen_ai.output.messages as the span carries it, usually JSON")
    input_tokens: int | None = Field(
        description="gen_ai.usage.input_tokens: every input token, cached ones included, as the GenAI conventions ask"
    )
    output_tokens: int | None
    cache_read_tokens: int | None = Field(
        default=None, description="gen_ai.usage.cache_read.input_tokens: of the input, read from the prompt cache"
    )
    cache_creation_tokens: int | None = Field(
        default=None, description="gen_ai.usage.cache_creation.input_tokens: of the input, written to the prompt cache"
    )
    failure: str | None = Field(
        default=None,
        description="Why the call failed: the model API's error answer as recorded on the wire, or the error the "
        "agent's span reports (`error.type`, an error status); None when it was answered",
    )

    @property
    def uncached_input_tokens(self) -> int | None:
        """The input tokens billed at the model's base rate: every input token but the cached ones."""
        if self.input_tokens is None:
            return None
        return self.input_tokens - (self.cache_read_tokens or 0) - (self.cache_creation_tokens or 0)


class EventTrace(Model):
    """The agent's side of one world event."""

    seq: int
    trace_id: str | None = Field(description="From the call's traceparent; None when it carried none")
    caller: StoredSpan | None = Field(description="The agent's span that made the call, when it was received")
    ancestors: list[StoredSpan] = Field(description="The caller's parent, its parent, and so on up to the root")
    genai: list[StoredSpan] = Field(description="Every span of the trace with a gen_ai.* attribute")
    model_call: ModelCall | None = Field(description="The model call that led to the event")
    joined_by: JoinedBy | None = Field(description="How model_call was found; None when it was not")


def _text(value: AttributeValue | None) -> str | None:
    if value is None:
        return None
    return value.value if isinstance(value, StringValue) else value.model_dump_json()


def _count(value: AttributeValue | None) -> int | None:
    return value.value if isinstance(value, IntValue) else None


def _first(stored: StoredSpan, *keys: str) -> AttributeValue | None:
    return next((v for v in (stored.span.attribute(k) for k in keys) if v is not None), None)


def is_genai(stored: StoredSpan) -> bool:
    return any(a.key.startswith(GENAI) for a in stored.span.attributes)


def is_model_call(stored: StoredSpan) -> bool:
    """A span the GenAI conventions mark as a call to a model: its operation says so, or it names none and
    carries a model."""
    if stored.source is SpanSource.LOG:
        return False  # a prompt or an answer logged as an event belongs to a call; it is not one
    operation = _text(stored.span.attribute("gen_ai.operation.name"))
    if operation is not None:
        return operation in MODEL_OPERATIONS
    return _first(stored, "gen_ai.request.model", "gen_ai.response.model") is not None


_TwinKey = tuple[str, str, int, int]


def _twin_key(stored: StoredSpan) -> _TwinKey | None:
    """What an exported span and the wire span of the same call both read from the call's answer; None when the
    span reports no model or no token count, and so cannot be told to be anyone's twin."""
    model = _text(_first(stored, "gen_ai.response.model", "gen_ai.request.model"))
    taken = _count(_first(stored, "gen_ai.usage.input_tokens", "gen_ai.usage.prompt_tokens"))
    given = _count(_first(stored, "gen_ai.usage.output_tokens", "gen_ai.usage.completion_tokens"))
    if model is None or taken is None or given is None:
        return None
    return (stored.run_id, model, taken, given)


def twins(spans: Sequence[StoredSpan]) -> frozenset[str]:
    """The span ids of every wire span that is the twin of a span the agent exported for the same call (see the
    module's rule): what every count, cost and join leaves out. Read over a whole run's spans."""
    exported: Counter[_TwinKey] = Counter()
    wired: list[tuple[_TwinKey, StoredSpan]] = []
    for stored in spans:
        if not is_model_call(stored):
            continue
        key = _twin_key(stored)
        if key is None:
            continue
        if stored.source is SpanSource.RECEIVED:
            exported[key] += 1
        elif stored.source is SpanSource.WIRE:
            wired.append((key, stored))
    dropped: set[str] = set()
    for key, stored in sorted(wired, key=lambda w: (w[1].span.start, w[1].span.span_id)):
        if exported[key] > 0:
            exported[key] -= 1
            dropped.add(stored.span.span_id)
    return frozenset(dropped)


def agent_model_calls(spans: Sequence[StoredSpan]) -> list[StoredSpan]:
    """Every call the agent made to a model, once: each model-call span but the wire twins of the ones it exported
    (`twins`), in the order given."""
    dropped = twins(spans)
    return [s for s in spans if is_model_call(s) and s.span.span_id not in dropped]


def per_wake(spans: list[StoredSpan], wakes: list[int]) -> list[WakeModelCalls] | None:
    """How many model calls each wake made, each call once (`agent_model_calls`), by the wake each span is placed
    in; None when no span is a model call at all, since then nobody can tell a wake that made none from an agent
    that reports none."""
    calls = [s.wake for s in agent_model_calls(spans)]
    if not calls:
        return None
    return [WakeModelCalls(wake=w, calls=calls.count(w)) for w in wakes]


INPUT_EVENTS = ("gen_ai.system.message", "gen_ai.user.message", "gen_ai.assistant.message", "gen_ai.tool.message")
OUTPUT_EVENTS = ("gen_ai.choice",)
EVENT_BODY = "gen_ai.event.body"


def _logged(events: list[StoredSpan], names: tuple[str, ...]) -> str | None:
    """The bodies of the GenAI log events of a call, in the order they were logged, as one JSON array of
    `{"event": name, "body": body}`; None when there is none."""
    found = sorted((e for e in events if e.span.name in names), key=lambda e: e.span.start)
    if not found:
        return None
    bodies = [_text(e.span.attribute(EVENT_BODY)) or "null" for e in found]
    return (
        "[" + ",".join(f'{{"event": "{e.span.name}", "body": {b}}}' for e, b in zip(found, bodies, strict=True)) + "]"
    )


def model_call(stored: StoredSpan, logged: list[StoredSpan] | None = None) -> ModelCall:
    """The call as its span carries it; what it was asked and answered, when the span holds neither, from the
    GenAI log events (`logged`) kept as its children."""
    span = stored.span
    children = [e for e in logged or [] if e.source is SpanSource.LOG and e.span.parent_span_id == span.span_id]
    asked = _text(_first(stored, "gen_ai.input.messages", "gen_ai.prompt")) or _logged(children, INPUT_EVENTS)
    answered = _text(_first(stored, "gen_ai.output.messages", "gen_ai.completion")) or _logged(children, OUTPUT_EVENTS)
    return ModelCall(
        trace_id=span.trace_id,
        span_id=span.span_id,
        name=span.name,
        source=stored.source,
        wake=stored.wake,
        started=span.start,
        ended=span.end,
        model=_text(_first(stored, "gen_ai.response.model", "gen_ai.request.model")),
        system=_text(_first(stored, "gen_ai.provider.name", "gen_ai.system")),
        system_instructions=_text(span.attribute("gen_ai.system_instructions")),
        input_messages=asked,
        output_messages=answered,
        input_tokens=_count(_first(stored, "gen_ai.usage.input_tokens", "gen_ai.usage.prompt_tokens")),
        output_tokens=_count(_first(stored, "gen_ai.usage.output_tokens", "gen_ai.usage.completion_tokens")),
        cache_read_tokens=_count(span.attribute("gen_ai.usage.cache_read.input_tokens")),
        cache_creation_tokens=_count(span.attribute("gen_ai.usage.cache_creation.input_tokens")),
        failure=_failure(stored),
    )


def _failure(stored: StoredSpan) -> str | None:
    """Why a model call failed, as its span says; None when nothing says it did."""
    span = stored.span
    code = span.attribute("http.response.status_code")
    status = int(code.value) if isinstance(code, StringValue) and code.value.isdigit() else _count(code)
    if status is not None and status >= 400:
        said = _text(span.attribute("minutehand.response.body"))
        try:
            error = json.loads(said or "")["error"]
            message = error["message"] if isinstance(error, dict) else error
        except (ValueError, KeyError, TypeError):
            message = None
        return f"answered {status}" + (f": {message}" if isinstance(message, str) and message else "")
    error_type = _text(span.attribute("error.type"))
    if error_type is not None or span.status is SpanStatus.ERROR:
        return "; ".join(p for p in (error_type, span.status_message) if p) or "the span reports an error"
    return None


def caller_of(traceparent: str | None) -> tuple[str, str] | None:
    """The trace id and span id a W3C `traceparent` names, when it is one."""
    if traceparent is None:
        return None
    parts = traceparent.strip().lower().split("-")
    if len(parts) < 4 or len(parts[1]) != 32 or len(parts[2]) != 16:
        return None
    trace_id, span_id = parts[1], parts[2]
    if any(c not in "0123456789abcdef" for c in trace_id + span_id) or set(trace_id) == {"0"} or set(span_id) == {"0"}:
        return None  # W3C: an id of all zeros is invalid
    return trace_id, span_id


def _last_before(candidates: list[StoredSpan], cutoff: datetime) -> StoredSpan | None:
    before = [s for s in candidates if s.span.end <= cutoff]
    return max(before, key=lambda s: s.span.end) if before else None


def trace_of(event: WorldEvent, world: Store, dropped: frozenset[str] | None = None) -> EventTrace:
    """The agent's side of `event` (see the module's rule). `dropped` is `twins` of the run's spans, read here when
    not given; a caller joining many events reads it once and passes it."""
    dropped = twins(world.spans()) if dropped is None else dropped
    caller_ids = caller_of(event.exchange.traceparent if event.exchange is not None else None)
    caller: StoredSpan | None = None
    ancestors: list[StoredSpan] = []
    genai: list[StoredSpan] = []
    found: StoredSpan | None = None
    if caller_ids is not None:
        trace_id, span_id = caller_ids
        spans = world.spans(trace_id=trace_id)
        by_id = {s.span.span_id: s for s in spans}
        caller = by_id[span_id] if span_id in by_id else None
        parent = caller.span.parent_span_id if caller is not None else None
        while parent is not None and parent in by_id and all(a.span.span_id != parent for a in ancestors):
            ancestors.append(by_id[parent])
            parent = by_id[parent].span.parent_span_id
        genai = [s for s in spans if is_genai(s)]
        cutoff = caller.span.start if caller is not None else event.wall_time
        found = _last_before([s for s in genai if is_model_call(s) and s.span.span_id not in dropped], cutoff)
    if found is not None:
        joined: JoinedBy | None = JoinedBy.TRACE
    else:
        in_wake = [
            s
            for s in world.spans(wake=event.wake)
            if is_model_call(s)
            and s.span.span_id not in dropped
            and (s.source is SpanSource.RECEIVED or s.after_seq < event.seq)
        ]
        found = by_content(event, in_wake, world)
        if found is not None:
            joined = JoinedBy.CONTENT
        else:
            found = _last_before(in_wake, event.wall_time)
            joined = JoinedBy.WAKE if found is not None else None
    return EventTrace(
        seq=event.seq,
        trace_id=caller_ids[0] if caller_ids is not None else None,
        caller=caller,
        ancestors=ancestors,
        genai=genai,
        model_call=model_call(found, world.spans(trace_id=found.span.trace_id)) if found is not None else None,
        joined_by=joined,
    )


def by_content(event: WorldEvent, candidates: list[StoredSpan], world: Store) -> StoredSpan | None:
    """The model call that wrote the message `event` sent, by its text alone (see the module's rule); None when the
    event is no message, its text is shorter than `CONTENT_LEAST`, or no call answered it verbatim."""
    if not isinstance(event.after, MessageSnapshot):
        return None
    said = event.after.text.strip()
    if len(said) < CONTENT_LEAST:
        return None
    wrote = [
        s
        for s in candidates
        if s.span.end <= event.wall_time and said in _answered(model_call(s, world.spans(trace_id=s.span.trace_id)))
    ]
    return max(wrote, key=lambda s: s.span.end) if wrote else None


def _answered(call: ModelCall) -> str:
    """Everything the call answered, as one text: its output messages as the span carries them, then every string
    inside them read as JSON (a tool call's arguments are JSON inside JSON), each on its own line."""
    if call.output_messages is None:
        return ""
    return "\n".join([call.output_messages, *_strings(call.output_messages)])


def _strings(text: str, depth: int = 0) -> list[str]:
    if depth > 4:
        return []
    try:
        parsed: object = json.loads(text)
    except ValueError:
        return []
    found: list[str] = []
    stack: list[object] = [parsed]
    while stack:
        item = stack.pop()
        if isinstance(item, str):
            found.append(item)
            found += _strings(item, depth + 1)
        elif isinstance(item, list):
            stack.extend(item)  # pyright: ignore[reportUnknownArgumentType]
        elif isinstance(item, dict):
            stack.extend(item.values())  # pyright: ignore[reportUnknownArgumentType, reportUnknownMemberType]
    return found


def _texts(parts: object) -> list[str]:
    """The text of GenAI parts (`[{"type": "text", "content": ...}]`), or of a plain string."""
    if isinstance(parts, str):
        return [parts]
    if not isinstance(parts, list):
        return []
    return [p["content"] for p in parts if isinstance(p, dict) and isinstance(p.get("content"), str)]


def instructions_of(call: ModelCall) -> str | None:
    """The system prompt the agent gave its model in this call: the span's system instructions, else the system
    messages among its input (a chat-completions call keeps them there). None when it gave none."""
    found: list[str] = []
    if call.system_instructions:
        try:
            found = _texts(json.loads(call.system_instructions))
        except json.JSONDecodeError:
            found = [call.system_instructions]
    if not found and call.input_messages:
        try:
            messages = json.loads(call.input_messages)
        except json.JSONDecodeError:
            messages = []
        for message in messages if isinstance(messages, list) else []:
            if isinstance(message, dict) and message.get("role") in ("system", "developer"):
                found += _texts(message.get("parts", message.get("content")))
    text = "\n\n".join(t.strip() for t in found if t.strip())
    return text or None


FRAMEWORK_LINES = 2
"""How many lines two system prompts may differ by and still be one prompt: a framework writes a line or two of its own
into each call (a request id, a turn counter), which makes no prompt of the agent's a new one."""


def _same(one: str, other: str) -> bool:
    a, b = set(one.splitlines()), set(other.splitlines())
    shared, only_a, only_b = a & b, a - b, b - a
    return (
        len(only_a) <= FRAMEWORK_LINES
        and len(only_b) <= FRAMEWORK_LINES
        and len(shared) > max(len(only_a), len(only_b))
    )


def agent_instructions(spans: list[StoredSpan]) -> list[str]:
    """Every distinct system prompt the agent gave its model during the run, in the order it first gave each, each as
    it last gave it: the agent's own statement of its work, which the assessment reads where an older scenario read
    a goal. Prompts that differ only by a line or two a framework writes into each call are one prompt."""
    seen: list[str] = []
    logged = [s for s in spans if s.source is SpanSource.LOG]
    for stored in spans:
        if not is_model_call(stored):
            continue
        text = instructions_of(model_call(stored, logged))
        if text is None:
            continue
        same = next((i for i, earlier in enumerate(seen) if _same(earlier, text)), None)
        if same is None:
            seen.append(text)
        else:
            seen[same] = text
    return seen
