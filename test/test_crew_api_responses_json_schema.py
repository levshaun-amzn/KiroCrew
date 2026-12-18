"""``text.format: json_schema`` on ``POST /v1/responses``: the answer as data.

The route runs over the stand-in turn of ``test_crew_api_responses.py``. The stand-in
hands its result to the gateway as the ``submit_result`` tool would: through
``crew_api_structured_output.submit`` on the turn's own session.
"""

from __future__ import annotations

import json
from typing import Any

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from test_crew_api_response_stream import _ask_stream, _deltas, _types
from test_crew_api_responses import _hermetic_home  # noqa: F401 -- autouse fixture
from test_crew_api_responses import (
    ASK,
    _ask,
    _contract_error,
    _no_slot_left,
    _Turn,
    _valid,
)
from test_crew_api_responses import client as _responses_client

from kiro_crew.dashboard import crew_api_responses as responses
from kiro_crew.dashboard import crew_api_structured_output as structured
from kiro_crew.dashboard.crew_api_response_records import STORE_KEY
from kiro_crew.dashboard.handlers import crew_api_turn_result
from kiro_crew.mcp_shared_listing import within_policy
from kiro_crew.mcp_shared_policy import ToolPolicy, parse_result_tool
from kiro_crew.mcp_tools import build_tool_list, build_tool_names
from kiro_crew.mcp_tools.catalog.result import RESULT_TOOL
from kiro_crew.prompt_segments import SOURCE_INJECTED, segments_of
from kiro_crew.testing.synthetic_credentials import github_classic

client = _responses_client  # the route fixture of the POST /v1/responses tests

SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "verdict": {"type": "string", "enum": ["approve", "reject"]},
        "reasons": {"type": "array", "items": {"type": "string"}, "maxItems": 5},
        "score": {"type": "integer", "minimum": 0, "maximum": 10},
    },
    "required": ["verdict", "reasons"],
    "additionalProperties": False,
}
FORMAT = {"type": "json_schema", "name": "review_verdict", "schema": SCHEMA, "strict": True}
ASKED = {**ASK, "text": {"format": FORMAT}}
GOOD = {"verdict": "approve", "reasons": ["tests cover it"], "score": 8}


class _ResultTurn(_Turn):
    """A stand-in turn that hands each of *results* in turn to the gateway, one per
    turn the route starts; ``None`` hands nothing, a list hands each one."""

    def __init__(self, results: list[Any]) -> None:
        super().__init__([("chunk", "Here is my review.", None)])
        self.results = list(results)
        self.answers: list[str | None] = []

    async def __call__(self, state: Any, slot: Any, message: str, **kwargs: Any) -> None:
        given = self.results.pop(0) if self.results else None
        for result in given if isinstance(given, list) else [given]:
            if result is not None:
                turn = structured.turn_of(slot)
                assert turn is not None
                self.answers.append(structured.submit(turn, result))
        await super().__call__(state, slot, message, **kwargs)


def _turn(client, monkeypatch, results: list[Any]) -> _ResultTurn:
    turn = _ResultTurn(results)
    monkeypatch.setattr(responses, "_run_chat", turn)
    client.turn = turn
    return turn


def _text(body: dict[str, Any]) -> str:
    (item,) = body["output"]
    (part,) = item["content"]
    return str(part["text"])


# ── the format a request sends ──────────────────────────────────────────────


def test_a_json_schema_format_is_parsed_and_kept_on_the_request() -> None:
    parsed = responses.parse_request({**ASKED, "text": {"format": {**FORMAT, "description": "d"}}})
    assert parsed.output_format == structured.ResultFormat("review_verdict", SCHEMA, SCHEMA, "d")
    assert parsed.ignored == []
    assert responses.parse_request(ASK).output_format is None


@pytest.mark.parametrize(
    "change",
    [
        {"name": None},
        {"name": ""},
        {"name": "has space"},
        {"name": "n" * 65},
        {"schema": None},
        {"schema": {}},
        {"schema": {"type": "array", "items": {"type": "string"}}},
        {"schema": {"type": "object", "properties": {"a": {"oneOf": [{"type": "string"}]}}}},
        {"schema": {"type": "object", "properties": {"a": {"$ref": "#/$defs/x"}}}},
        {"schema": {"type": "object", "properties": {"a": {"type": 7}}}},
        {"schema": {"type": "object", "properties": {"a": "string"}}},
        {"schema": {"type": "object", "properties": {"a": {"type": "string", "pattern": "("}}}},
        {
            "schema": {
                "type": "object",
                "properties": {"a": {"type": "string", "pattern": "a" * 513}},
            }
        },
        {"description": 3},
        {"strict": "yes"},
        {"unknown": 1},
    ],
)
def test_a_format_the_gateway_cannot_run_is_a_400(change) -> None:
    with pytest.raises(responses.Refusal) as caught:
        responses.parse_request({**ASK, "text": {"format": {**FORMAT, **change}}})
    assert (caught.value.status, caught.value.code) == (400, "invalid_request")


def _nested(levels: int) -> dict[str, Any]:
    schema: dict[str, Any] = {"type": "string"}
    for _ in range(levels - 1):
        schema = {"type": "object", "properties": {"x": schema}}
    return schema


def test_the_schema_nests_at_most_five_levels_and_names_at_most_100_properties() -> None:
    def parse(schema: dict[str, Any]) -> None:
        responses.parse_request({**ASK, "text": {"format": {**FORMAT, "schema": schema}}})

    parse(_nested(5))
    with pytest.raises(responses.Refusal):
        parse(_nested(6))
    many = {f"p{n}": {"type": "string"} for n in range(100)}
    parse({"type": "object", "properties": many})
    with pytest.raises(responses.Refusal):
        parse({"type": "object", "properties": {**many, "one_more": {"type": "string"}}})


def test_the_request_contract_accepts_the_format() -> None:
    _valid("CreateResponseRequest", ASKED)


# ── the session's tool ──────────────────────────────────────────────────────


def test_no_session_lists_the_result_tool_unless_its_policy_gives_it() -> None:
    assert RESULT_TOOL in build_tool_names()
    assert RESULT_TOOL not in [tool["name"] for tool in build_tool_list()]
    plain = ToolPolicy(frozenset(), "")
    assert within_policy("kirocrew-core", [{"name": "wait"}], plain) == [{"name": "wait"}]


def test_a_result_turns_session_lists_the_tool_with_the_requests_schema() -> None:
    slot = type("Slot", (), {})()
    result_format = structured.parse_format(FORMAT)
    structured.attach(slot, result_format)
    answer = structured.with_result_tool(None, slot)
    assert answer is not None
    policy = ToolPolicy(
        frozenset({"wait"}),
        "",
        included={"kirocrew-core": frozenset({"wait"})},
        result_tool=parse_result_tool(answer["result_tool"]),
    )
    # The agent's own policy narrows the server to nothing; the turn's tool stays.
    (tool,) = within_policy("kirocrew-core", [{"name": "wait"}], policy)
    assert tool["name"] == RESULT_TOOL
    assert tool["inputSchema"] == SCHEMA
    assert "review_verdict" in tool["description"]
    assert within_policy("kirocrew-cron", [{"name": "cron_add"}], policy) == [{"name": "cron_add"}]
    assert structured.with_result_tool({"exclude": ["x"]}, slot)["exclude"] == ["x"]
    assert structured.with_result_tool({"exclude": ["x"]}, object()) == {"exclude": ["x"]}


@pytest.mark.parametrize(
    "raw",
    [None, "tool", {"name": "other", "description": "", "inputSchema": {}}, {"name": RESULT_TOOL}],
)
def test_a_result_tool_of_another_shape_lists_nothing(raw) -> None:
    assert parse_result_tool(raw) is None


def test_arguments_are_checked_against_the_schema() -> None:
    turn = structured.ResultTurn(structured.parse_format(FORMAT))
    assert structured.submit(turn, {"verdict": "maybe", "reasons": []}) is not None
    assert structured.submit(turn, {"verdict": "approve"}) == "arguments.reasons: required"
    assert structured.submit(turn, {**GOOD, "extra": 1}) is not None
    assert turn.result is None
    assert structured.submit(turn, {**GOOD, "score": 8.0}) is None
    assert turn.result == GOOD and isinstance(turn.result["score"], int)


# ── the route that keeps a result ───────────────────────────────────────────


class _Slots:
    def __init__(self, slots: dict[str, Any]) -> None:
        self._slots = slots

    def get_slot(self, key: str) -> Any:
        return self._slots.get(key)


@web.middleware
async def _internal(request: web.Request, handler: Any) -> web.StreamResponse:
    """Stands in for token auth: the internal secret matched unless the test says not."""
    request["internal_auth"] = not request.headers.get("X-Test-No-Secret")
    return await handler(request)


@pytest.mark.asyncio
async def test_the_route_keeps_a_result_only_for_the_callers_own_turn(monkeypatch) -> None:
    def _attested(_request: Any, key: str) -> bool:
        return key != "dashboard:other"

    monkeypatch.setattr(crew_api_turn_result, "session_key_is_attested", _attested)
    slot = type("Slot", (), {})()
    turn = structured.attach(slot, structured.parse_format(FORMAT))
    app = web.Application(middlewares=[_internal])
    app["state"] = _Slots({"resp-1": slot, "plain": type("Slot", (), {})()})
    app.router.add_post("/api/crew-api/turn-result", crew_api_turn_result.api_crew_api_turn_result)
    async with TestClient(TestServer(app)) as http:

        async def call(key: str, body: Any, **headers: str) -> tuple[int, dict[str, Any]]:
            answer = await http.post(
                "/api/crew-api/turn-result", json=body, headers={"X-Session-Key": key, **headers}
            )
            return answer.status, await answer.json()

        no_secret = {"X-Test-No-Secret": "1"}
        assert (await call("dashboard:resp-1", {"arguments": GOOD}, **no_secret))[0] == 403
        assert (await call("dashboard:other", {"arguments": GOOD}))[0] == 403
        assert (await call("dashboard:plain", {"arguments": GOOD}))[0] == 404
        assert (await call("subagent:x", {"arguments": GOOD}))[0] == 404
        assert (await call("dashboard:resp-1", {"arguments": "x"}))[0] == 400
        status, wrong = await call("dashboard:resp-1", {"arguments": {"verdict": "approve"}})
        assert (status, wrong["error"]) == (422, "arguments.reasons: required")
        assert turn.result is None
        assert await call("dashboard:resp-1", {"arguments": GOOD}) == (200, {"ok": True})
        assert turn.result == GOOD


# ── the answer ──────────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_the_result_is_the_answer_as_json_and_the_prompt_asks_for_it(
    client, monkeypatch
) -> None:
    turn = _turn(client, monkeypatch, [GOOD])
    response, body = await _ask(client, ASKED)
    assert response.status == 200, body
    _valid("Response", body)
    assert body["status"] == "completed"
    assert json.loads(_text(body)) == GOOD
    (entered,) = turn.entered
    assert segments_of(entered["message"])[-1] == (
        SOURCE_INJECTED,
        "\n\n" + structured.instruction(structured.parse_format(FORMAT)),
    )
    record = client.app[STORE_KEY].load(body["id"])
    assert record is not None and record["response"] == body
    _no_slot_left(client)


@pytest.mark.asyncio
async def test_a_wrong_result_then_a_right_one_in_the_same_turn_is_the_answer(
    client, monkeypatch
) -> None:
    turn = _turn(client, monkeypatch, [[{"verdict": "approve"}, GOOD]])
    response, body = await _ask(client, ASKED)
    assert response.status == 200, body
    assert turn.answers == ["arguments.reasons: required", None]
    assert json.loads(_text(body)) == GOOD
    assert len(turn.entered) == 1


@pytest.mark.asyncio
async def test_a_turn_without_a_result_is_asked_once_more(client, monkeypatch) -> None:
    turn = _turn(client, monkeypatch, [None, GOOD])
    response, body = await _ask(client, ASKED)
    assert response.status == 200, body
    assert body["status"] == "completed"
    assert json.loads(_text(body)) == GOOD
    first, nudge = turn.entered
    assert nudge["slot"] is first["slot"]
    assert segments_of(nudge["message"]) == ((SOURCE_INJECTED, structured.NUDGE),)
    assert nudge["kwargs"] == {"_directive_user_origin": True, "_message_is_typed": False}


@pytest.mark.asyncio
async def test_a_turn_with_still_no_result_is_incomplete(client, monkeypatch) -> None:
    turn = _turn(client, monkeypatch, [None, None])
    response, body = await _ask(client, ASKED)
    assert response.status == 200, body
    _valid("Response", body)
    assert body["status"] == "incomplete"
    assert body["incomplete_details"] == {"reason": "output_schema_mismatch"}
    assert body["output"] == []
    assert len(turn.entered) == 2


@pytest.mark.asyncio
async def test_a_turn_that_did_not_complete_keeps_its_status_and_no_text(
    client, monkeypatch
) -> None:
    turn = _turn(client, monkeypatch, [GOOD])
    turn.stop_reason = "cancelled"
    response, body = await _ask(client, ASKED)
    assert response.status == 200, body
    assert body["status"] == "cancelled"
    assert body["output"] == []
    assert len(turn.entered) == 1


@pytest.mark.asyncio
async def test_a_credential_in_the_result_is_masked_and_the_text_stays_json(
    client, monkeypatch
) -> None:
    secret = github_classic(seed=31)
    _turn(client, monkeypatch, [{"verdict": "reject", "reasons": [f"token {secret} leaked"]}])
    response, body = await _ask(client, ASKED)
    assert response.status == 200, body
    text = _text(body)
    assert secret not in text
    assert json.loads(text)["verdict"] == "reject"


@pytest.mark.asyncio
async def test_a_stream_sends_the_result_alone_once_the_turn_ends(client, monkeypatch) -> None:
    _turn(client, monkeypatch, [GOOD])
    response, events = await _ask_stream(client, {**ASKED, "stream": True})
    assert response.status == 200
    for event in events:
        _valid("ResponseStreamEvent", event)
    assert _types(events) == [
        "response.created",
        "response.in_progress",
        "response.output_item.added",
        "response.content_part.added",
        "response.output_text.delta",
        "response.output_text.done",
        "response.content_part.done",
        "response.output_item.done",
        "response.completed",
    ]
    assert json.loads(_deltas(events)) == GOOD
    final = events[-1]["response"]
    assert json.loads(_text(final)) == GOOD
    assert "Here is my review." not in json.dumps(events)


@pytest.mark.asyncio
async def test_a_stream_with_no_result_ends_incomplete_with_no_text(client, monkeypatch) -> None:
    _turn(client, monkeypatch, [None, None])
    response, events = await _ask_stream(client, {**ASKED, "stream": True})
    assert response.status == 200
    assert _types(events) == ["response.created", "response.in_progress", "response.incomplete"]
    assert events[-1]["response"]["incomplete_details"] == {"reason": "output_schema_mismatch"}


@pytest.mark.asyncio
async def test_a_bad_schema_is_a_400_and_runs_nothing(client, monkeypatch) -> None:
    turn = _turn(client, monkeypatch, [GOOD])
    bad = {**ASK, "text": {"format": {**FORMAT, "schema": {"type": "object", "anyOf": []}}}}
    response, body = await _ask(client, bad)
    _contract_error(response, body, 400, "invalid_request")
    assert turn.entered == []


# ── fixes from review ───────────────────────────────────────────────────────


def test_a_pattern_the_regex_engine_cannot_hold_is_a_400() -> None:
    schema = {
        "type": "object",
        "properties": {"a": {"type": "string", "pattern": "a{99999999999}"}},
    }
    with pytest.raises(responses.Refusal) as caught:
        responses.parse_request({**ASK, "text": {"format": {**FORMAT, "schema": schema}}})
    assert (caught.value.status, caught.value.code) == (400, "invalid_request")


def test_result_patterns_use_ascii_classes_but_the_tool_keeps_the_original() -> None:
    slot = type("Slot", (), {})()
    pattern = r"^\d+$"
    schema = {
        "type": "object",
        "properties": {
            "rows": {
                "type": "array",
                "items": {
                    "type": "object",
                    "additionalProperties": {"type": "string", "pattern": pattern},
                },
            },
        },
    }
    turn = structured.attach(slot, structured.parse_format({**FORMAT, "schema": schema}))
    policy = structured.with_result_tool(None, slot)
    assert policy is not None
    desc = policy["result_tool"]["inputSchema"]
    assert desc["properties"]["rows"]["items"]["additionalProperties"]["pattern"] == pattern
    assert "does not match pattern" in str(structured.submit(turn, {"rows": [{"id": "\u0661"}]}))
    assert turn.result is None
    good = {"rows": [{"id": "7"}]}
    assert structured.submit(turn, good) is None
    assert turn.result == good


def test_a_result_past_the_store_limit_is_a_tool_error(monkeypatch) -> None:
    schema = {"type": "object", "properties": {"x": {"type": "string"}}}
    turn = structured.ResultTurn(structured.parse_format({**FORMAT, "schema": schema}))
    monkeypatch.setattr(structured, "MAX_REPLY_BYTES", 11)
    assert "11 UTF-8 bytes" in str(structured.submit(turn, {"x": "éa"}))
    assert turn.result is None
    assert structured.submit(turn, {"x": "é"}) is None
    assert turn.result == {"x": "é"}


def test_a_format_past_its_size_limit_is_a_400() -> None:
    big = {**FORMAT, "description": "d" * structured.MAX_FORMAT_BYTES}
    with pytest.raises(responses.Refusal) as caught:
        responses.parse_request({**ASK, "text": {"format": big}})
    assert (caught.value.status, caught.value.code) == (400, "invalid_request")


def test_nested_const_enum_and_unique_items_compare_as_json() -> None:
    schema = {
        "type": "object",
        "properties": {
            "c": {"const": {"on": True}},
            "e": {"enum": [[1, {"k": False}]]},
            "u": {"type": "array", "uniqueItems": True},
        },
    }
    turn = structured.ResultTurn(structured.parse_format({**FORMAT, "schema": schema}))
    assert structured.submit(turn, {"c": {"on": 1}}) is not None
    assert structured.submit(turn, {"e": [1, {"k": 0}]}) is not None
    assert structured.submit(turn, {"u": [1, 1.0]}) is not None
    assert (
        structured.submit(turn, {"c": {"on": True}, "e": [1.0, {"k": False}], "u": [1, True]})
        is None
    )


def test_a_result_redaction_would_break_is_a_tool_error() -> None:
    secret = github_classic(seed=37)
    open_schema = {"type": "object", "additionalProperties": {"type": "string"}}
    turn = structured.ResultTurn(structured.parse_format({**FORMAT, "schema": open_schema}))
    assert "property name" in str(structured.submit(turn, {secret: "x"}))
    exact = {
        "type": "object",
        "properties": {"t": {"type": "string", "minLength": len(secret), "maxLength": len(secret)}},
    }
    turn = structured.ResultTurn(structured.parse_format({**FORMAT, "schema": exact}))
    assert "no longer matches" in str(structured.submit(turn, {"t": secret}))
    assert turn.result is None


def test_a_policy_that_narrows_core_still_lets_its_result_tool_be_called() -> None:
    slot = type("Slot", (), {})()
    structured.attach(slot, structured.parse_format(FORMAT))
    answer = structured.with_result_tool(None, slot)
    assert answer is not None
    narrowed = ToolPolicy(
        frozenset({RESULT_TOOL}),
        "",
        included={"kirocrew-core": frozenset()},
        result_tool=parse_result_tool(answer["result_tool"]),
    )
    assert narrowed.gives_result_tool("kirocrew-core", RESULT_TOOL)
    assert not narrowed.gives_result_tool("kirocrew-core", "wait")
    assert not narrowed.gives_result_tool("kirocrew-cron", RESULT_TOOL)
    assert not ToolPolicy(frozenset(), "").gives_result_tool("kirocrew-core", RESULT_TOOL)


# ── the result call needs no owner ──────────────────────────────────────────


class _Client:
    def __init__(self, answer: bool = True) -> None:
        self.approved: list[str] = []
        self.answer = answer

    async def approve_tool(self, request_id: str, **_waivers: Any) -> bool:
        self.approved.append(request_id)
        return self.answer


def _call(tool: str = RESULT_TOOL, server: str = "kirocrew-core", **change: Any) -> Any:
    fields = {
        "mcp_identity_trusted": True,
        "tool_name": tool,
        "mcp_server_name": server,
        "request_id": "req-1",
        "tool_kind": "other",
        "child_low_fidelity": False,
        "child_calls_marked": True,
        **change,
    }
    return type("Event", (), fields)()


def _approval_turn(*, result: bool = True, answer: bool = True) -> Any:
    slot = type("Slot", (), {"agent": "mate"})()
    if result:
        structured.attach(slot, structured.parse_format(FORMAT))
    fields = {
        "slot": slot,
        "state": None,
        "session_key": "dashboard:resp-1",
        "_gate_failed_closed": True,
    }
    return type("Turn", (), fields)(), (_Client(answer))


@pytest.fixture
def _nobody_must_ask(monkeypatch):
    from kiro_crew import person_ask
    from kiro_crew.dashboard import chat_runner

    async def _no_person(*_args: Any, **_kwargs: Any) -> str:
        return ""

    monkeypatch.setattr(person_ask, "needs_person", _no_person)
    monkeypatch.setattr(chat_runner, "_operator_confirms_call", lambda *_args: False)
    monkeypatch.setattr(
        "kiro_crew.sel.sel", lambda: type("A", (), {"log_tool_invocation": lambda *a, **k: None})()
    )


@pytest.mark.asyncio
async def test_the_turns_own_result_call_is_approved_with_nobody_asked(_nobody_must_ask) -> None:
    turn, client = _approval_turn()
    turn.client = client
    assert await structured.approve_result_call(turn, _call(), False, {}) == "approved"
    assert client.approved == ["req-1"]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("result", "event", "person_needed"),
    [
        (False, _call(), False),
        (True, _call(tool="wait"), False),
        (True, _call(server="kirocrew-cron"), False),
        (True, _call(mcp_identity_trusted=False), False),
        (True, _call(child_low_fidelity=True), False),
        (True, _call(sub_session_id="child-1"), False),
        (True, _call(native_child_call=True), False),
        (True, _call(child_calls_marked=False), False),
        (True, _call(), True),
    ],
)
async def test_every_other_call_is_left_to_the_owner(
    _nobody_must_ask, result, event, person_needed
) -> None:
    turn, client = _approval_turn(result=result)
    turn.client = client
    assert await structured.approve_result_call(turn, event, person_needed, {}) == ""
    assert client.approved == []


@pytest.mark.asyncio
async def test_an_operator_confirm_pattern_still_asks(_nobody_must_ask, monkeypatch) -> None:
    from kiro_crew.dashboard import chat_runner

    monkeypatch.setattr(chat_runner, "_operator_confirms_call", lambda *_args: True)
    turn, client = _approval_turn()
    turn.client = client
    assert await structured.approve_result_call(turn, _call(), False, {}) == ""


@pytest.mark.asyncio
async def test_a_refused_approval_is_answered_refused(_nobody_must_ask) -> None:
    turn, client = _approval_turn(answer=False)
    turn.client = client
    assert await structured.approve_result_call(turn, _call(), False, {}) == "refused"


def test_an_unknown_type_name_and_a_deep_annotation_are_a_400() -> None:
    deep: Any = "leaf"
    for _ in range(40):
        deep = [deep]
    for schema in (
        {"type": "object", "properties": {"a": {"type": "str"}}},
        {"type": "object", "properties": {"a": {"type": "string", "examples": deep}}},
    ):
        with pytest.raises(responses.Refusal) as caught:
            responses.parse_request({**ASK, "text": {"format": {**FORMAT, "schema": schema}}})
        assert (caught.value.status, caught.value.code) == (400, "invalid_request")


def test_a_number_json_cannot_write_is_a_tool_error() -> None:
    schema = {"type": "object", "properties": {"x": {"type": "number"}}}
    turn = structured.ResultTurn(structured.parse_format({**FORMAT, "schema": schema}))
    assert "too large" in str(structured.submit(turn, {"x": float("inf")}))
    assert turn.result is None


def test_a_result_the_whole_text_redaction_would_change_is_a_tool_error(monkeypatch) -> None:
    schema = {"type": "object", "properties": {"x": {"type": "string"}}}
    turn = structured.ResultTurn(structured.parse_format({**FORMAT, "schema": schema}))
    # A redactor that sees a credential only beside its field name.
    monkeypatch.setattr(structured, "_redact", lambda text: text.replace('"x": "v"', '"x": "***"'))
    assert "read back" in str(structured.submit(turn, {"x": "v"}))
    assert turn.result is None
    assert structured.submit(turn, {"x": "w"}) is None


def test_a_schema_number_json_cannot_write_is_a_400() -> None:
    schema = {"type": "object", "properties": {"x": {"type": "number", "maximum": float("inf")}}}
    with pytest.raises(responses.Refusal) as caught:
        responses.parse_request({**ASK, "text": {"format": {**FORMAT, "schema": schema}}})
    assert (caught.value.status, caught.value.code) == (400, "invalid_request")


def test_a_result_deeper_than_the_bound_under_a_true_subschema_is_a_tool_error() -> None:
    deep: Any = 1
    for _ in range(40):
        deep = [deep]
    schema = {"type": "object", "properties": {"x": True}}
    turn = structured.ResultTurn(structured.parse_format({**FORMAT, "schema": schema}))
    assert "deeper" in str(structured.submit(turn, {"x": deep}))


@pytest.mark.asyncio
async def test_an_incomplete_turn_is_kept_and_its_conversation_goes_on(client, monkeypatch) -> None:
    _turn(client, monkeypatch, [None, None, GOOD])
    response, body = await _ask(client, ASKED)
    assert body["incomplete_details"] == {"reason": "output_schema_mismatch"}
    read = await client.get(f"/v1/responses/{body['id']}", headers={"X-Test-User": "U_OWNER"})
    assert read.status == 200
    assert (await read.json())["incomplete_details"] == {"reason": "output_schema_mismatch"}
    response, after = await _ask(client, {**ASKED, "previous_response_id": body["id"]})
    assert response.status == 200, after
    assert after["status"] == "completed"
    assert after["conversation"] == body["conversation"]


@pytest.mark.asyncio
async def test_a_result_turns_gate_fails_closed_and_an_open_one_approves_nothing(
    _nobody_must_ask,
) -> None:
    from kiro_crew.dashboard.crew_api_unattended import gate_fails_closed

    turn, client = _approval_turn()
    turn.client = client
    turn._gate_failed_closed = False
    assert await structured.approve_result_call(turn, _call(), False, {}) == ""
    assert await gate_fails_closed(turn) is True
    assert turn._gate_failed_closed is True
    assert await structured.approve_result_call(turn, _call(), False, {}) == "approved"


@pytest.mark.asyncio
async def test_an_approval_that_cannot_be_recorded_asks_the_owner(
    _nobody_must_ask, monkeypatch
) -> None:
    def _broken(*_args: Any, **_kwargs: Any) -> None:
        raise OSError("disk full")

    monkeypatch.setattr(
        "kiro_crew.sel.sel", lambda: type("A", (), {"log_tool_invocation": _broken})()
    )
    turn, client = _approval_turn()
    turn.client = client
    assert await structured.approve_result_call(turn, _call(), False, {}) == ""
    assert client.approved == []


def test_a_finished_request_forgets_its_result_turn() -> None:
    slot = type("Slot", (), {})()
    structured.attach(slot, structured.parse_format(FORMAT))
    structured.detach(slot)
    assert structured.turn_of(slot) is None
    assert structured.with_result_tool(None, slot) is None


@pytest.mark.asyncio
async def test_a_stop_between_the_row_and_the_answer_leaves_a_declined_row(monkeypatch) -> None:
    import asyncio

    from kiro_crew import person_ask
    from kiro_crew.dashboard import chat_runner

    async def _no_person(*_args: Any, **_kwargs: Any) -> str:
        return ""

    rows: list[str] = []
    monkeypatch.setattr(person_ask, "needs_person", _no_person)
    monkeypatch.setattr(chat_runner, "_operator_confirms_call", lambda *_args: False)
    monkeypatch.setattr(
        "kiro_crew.sel.sel",
        lambda: type("A", (), {"log_tool_invocation": lambda *a, **k: rows.append(k["outcome"])})(),
    )

    class _Stopped:
        async def approve_tool(self, *_args: Any, **_kwargs: Any) -> bool:
            raise asyncio.CancelledError

    turn, _client = _approval_turn()
    turn.client = _Stopped()
    with pytest.raises(asyncio.CancelledError):
        await structured.approve_result_call(turn, _call(), False, {})
    assert rows == ["auto_approved", "auto_approve_declined"]


@pytest.mark.asyncio
async def test_a_stop_asked_after_the_first_attempt_starts_no_second(client, monkeypatch) -> None:
    from kiro_crew.dashboard.crew_api_response_records import STOP_ASKED

    turn = _turn(client, monkeypatch, [None, GOOD])
    first = turn.__call__

    async def _stop_asked(state: Any, slot: Any, message: str, **kwargs: Any) -> None:
        for entry in client.app[STORE_KEY].live.values():
            entry[STOP_ASKED] = True
        await first(state, slot, message, **kwargs)

    monkeypatch.setattr(responses, "_run_chat", _stop_asked)
    response, body = await _ask(client, ASKED)
    assert response.status == 200, body
    assert body["status"] == "cancelled"
    assert body["output"] == []
    assert len(turn.entered) == 1


def test_a_lone_surrogate_in_a_result_is_a_tool_error() -> None:
    schema = {"type": "object", "properties": {"x": {"type": "string"}}}
    turn = structured.ResultTurn(structured.parse_format({**FORMAT, "schema": schema}))
    assert "surrogate" in str(structured.submit(turn, {"x": "a\ud800b"}))
    assert turn.result is None


def test_a_pattern_on_a_string_too_long_to_check_is_a_400() -> None:
    schema = {
        "type": "object",
        "properties": {"r": {"type": "string", "pattern": "^#", "minLength": 4097}},
    }
    with pytest.raises(responses.Refusal) as caught:
        responses.parse_request({**ASK, "text": {"format": {**FORMAT, "schema": schema}}})
    assert (caught.value.status, caught.value.code) == (400, "invalid_request")


@pytest.mark.parametrize(
    ("pattern", "checked"),
    [
        ("^approved$", "^approved\\Z"),
        ("a\\$b", "a\\$b"),
        ("[$]$", "[$]\\Z"),
        ("[]$]x$", "[]$]x\\Z"),
        ("[^]$]$", "[^]$]\\Z"),
        ("[\\^]$", "[\\^]\\Z"),
        ("[\\]]$", "[\\]]\\Z"),
        ("[^\\]]$", "[^\\]]\\Z"),
        ("[^a][\\^]$", "[^a][\\^]\\Z"),
        ("(a|b$)", "(a|b\\Z)"),
    ],
)
def test_an_end_anchor_is_rewritten_and_a_literal_dollar_is_not(pattern, checked) -> None:
    assert structured._end_anchors(pattern) == checked


def test_a_final_newline_does_not_meet_an_end_anchor() -> None:
    schema = {
        "type": "object",
        "properties": {"v": {"type": "string", "pattern": "^approved$"}},
        "required": ["v"],
    }
    result_format = structured.parse_format({**FORMAT, "schema": schema})
    turn = structured.ResultTurn(result_format)
    assert structured.submit(turn, {"v": "approved\n"}) is not None
    assert structured.submit(turn, {"v": "approved"}) is None
    tool = structured.descriptor(result_format.name, result_format.schema)
    assert tool["inputSchema"]["properties"]["v"]["pattern"] == "^approved$"


def test_the_pattern_cap_counts_each_end_anchor_as_two() -> None:
    def parse(pattern: str) -> None:
        schema = {"type": "object", "properties": {"v": {"type": "string", "pattern": pattern}}}
        responses.parse_request({**ASK, "text": {"format": {**FORMAT, "schema": schema}}})

    parse("a" * 506 + "$")
    with pytest.raises(responses.Refusal):
        parse("a" * 507 + "$")
