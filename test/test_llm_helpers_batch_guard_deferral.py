"""A batch-guard deferral on the LLM-helpers transport is not a security block.

``approve_tool`` answers both the batch write guard and the security floor with
``False``. Only the floor may reach a cron's verdict as "blocked by the security
gate"; a guard deferral the model retried one step later did its work.
"""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from unittest.mock import MagicMock, patch

import pytest

import kiro_crew.sel as sel_mod
from kiro_crew.hooks import ToolHookResult
from kiro_crew.llm_helpers import ToolApprovalPolicy, _resolve_permission, stream_and_collect
from kiro_crew.providers.base import EVENT_COMPLETE, EVENT_PERMISSION_REQUEST, LLMEvent
from kiro_crew.slack.gateway import _GateTally

_GUARD_REASON = "Blocked by the batch guard: the file write in this same step has not finished."


def _event(request_id: str, path: str = "notes.txt", tool: str = "artifact_list") -> LLMEvent:
    params = {"path": path}
    return LLMEvent(
        kind=EVENT_PERMISSION_REQUEST,
        title=f"@kirocrew-core/{tool}",
        request_id=request_id,
        tool_kind="other",
        tool_input=json.dumps(params),
        raw_tool_params=params,
        raw_params_trusted=True,
        mcp_identity_trusted=True,
        mcp_server_name="kirocrew-core",
        tool_name=tool,
    )


class _Provider:
    """Refuses the request ids in *refused*; keeps a guard reason for *deferred*."""

    def __init__(self, *, refused: set[str], deferred: set[str], events: list[LLMEvent]):
        self._refused = refused
        self._kept = {rid: _GUARD_REASON for rid in deferred}
        self._events = events
        self.approved: list[str] = []

    async def approve_tool(self, request_id: str) -> bool:
        if request_id in self._refused:
            return False
        self.approved.append(request_id)
        return True

    async def reject_tool(self, request_id: str) -> None:
        return None

    def take_batch_refusal(self, request_id: str) -> str | None:
        return self._kept.pop(request_id, None)

    async def stream(self, message: str) -> AsyncIterator[LLMEvent]:
        for event in self._events:
            yield event
        yield LLMEvent(kind=EVENT_COMPLETE, text="")


def _sel_rows() -> tuple[MagicMock, list[dict]]:
    rows: list[dict] = []
    stub = MagicMock()
    stub.log_tool_invocation.side_effect = lambda **kw: rows.append(kw)
    return stub, rows


async def _run_cron_turn(provider: _Provider) -> _GateTally:
    tally = _GateTally()
    stub, _rows = _sel_rows()
    with patch.object(sel_mod, "sel", lambda: stub):
        await stream_and_collect(
            provider,  # type: ignore[arg-type]
            "q",
            approval_policy=ToolApprovalPolicy.AUTO_APPROVE,
            retry_transient=False,
            on_tool_gate=tally.note,
        )
    return tally


@pytest.mark.asyncio
async def test_a_deferral_retried_next_step_reports_no_security_block() -> None:
    provider = _Provider(refused={"r1"}, deferred={"r1"}, events=[_event("r1"), _event("r2")])
    tally = await _run_cron_turn(provider)
    assert provider.approved == ["r2"]
    assert tally.refused == 0
    assert tally.refused_calls == []
    assert not tally.partially_blocked
    assert not tally.all_blocked


@pytest.mark.asyncio
async def test_a_deferral_retried_next_step_is_not_counted_as_lost() -> None:
    """A cron run's result names each call it lost, so a deferral whose
    identical retry was approved must not reach the tally at all."""
    provider = _Provider(refused={"r1"}, deferred={"r1"}, events=[_event("r1"), _event("r2")])
    tally = await _run_cron_turn(provider)
    assert provider.approved == ["r2"]
    assert (tally.approved, tally.unresolved) == (1, 0)


@pytest.mark.asyncio
async def test_a_deferral_resent_with_the_missing_value_is_not_counted_as_lost() -> None:
    """The guard asks for the call again once its batch has returned, and the
    resend carries the value it had to wait for, so its arguments differ."""
    provider = _Provider(
        refused={"r1"},
        deferred={"r1"},
        events=[_event("r1", "notes-<guessed>.txt"), _event("r2", "notes-0042.txt")],
    )
    tally = await _run_cron_turn(provider)
    assert provider.approved == ["r2"]
    assert (tally.approved, tally.unresolved) == (1, 0)


def test_a_stall_still_needs_its_identical_retry_beside_a_deferral() -> None:
    """A later approved call of its tool retires a deferral, only an identical
    one a stall, and a stall claims its retry first."""
    from kiro_crew.llm_helpers import _without_retried_stalls
    from kiro_crew.security.paths import UNVERIFIABLE_PATH_PREFIX

    stall = f"{UNVERIFIABLE_PATH_PREFIX} (symlink resolution did not complete). Path: 'a.py'"
    deferred = ("Write b.md", False, False, "", False, "fp-b", True, "write")
    stalled = ("Read a.py", False, True, stall, False, "fp-a", False, "read")
    other = ("Read c.py", True, False, "", False, "fp-c", False, "read")
    retry = ("Read a.py", True, False, "", False, "fp-a", False, "read")
    assert _without_retried_stalls([deferred, stalled, other]) == [
        deferred[:5],
        stalled[:5],
        other[:5],
    ]
    assert _without_retried_stalls([deferred, stalled, retry]) == [deferred[:5], retry[:5]]
    stalled_write = ("Write a.md", False, True, stall, False, "fp-w", False, "write")
    rewrite = ("Write a.md", True, False, "", False, "fp-w", False, "write")
    assert _without_retried_stalls([deferred, stalled_write, rewrite]) == [
        deferred[:5],
        rewrite[:5],
    ]


def test_one_approval_of_its_tool_retires_one_deferred_call() -> None:
    from kiro_crew.llm_helpers import _without_retried_stalls

    x = ("Write x.md", False, False, "", False, "fp-x", True, "write")
    y = ("Write y.md", False, False, "", False, "fp-y", True, "write")
    resent = ("Write x.md", True, False, "", False, "fp-x2", False, "write")
    read = ("Read z.md", True, False, "", False, "fp-z", False, "read")
    assert _without_retried_stalls([x, x, resent]) == [resent[:5]]
    assert _without_retried_stalls([x, y, x, resent]) == [y[:5], resent[:5]]
    assert _without_retried_stalls([x, resent, y]) == [resent[:5], y[:5]]
    assert _without_retried_stalls([x, resent, x]) == [resent[:5], x[:5]]
    assert _without_retried_stalls([x, y]) == [x[:5], y[:5]]
    assert _without_retried_stalls([x, read]) == [x[:5], read[:5]]


def test_an_identical_resend_retires_its_own_deferral_first() -> None:
    from kiro_crew.llm_helpers import _without_retried_stalls

    x = ("Write x.md", False, False, "", False, "fp-x", True, "write")
    y = ("Write y.md", False, False, "", False, "fp-y", True, "write")
    read = ("Read z.md", True, False, "", False, "fp-z", False, "read")
    x_retry = ("Write x.md", True, False, "", False, "fp-x", False, "write")
    y_retry = ("Write y.md", True, False, "", False, "fp-y", False, "write")
    assert _without_retried_stalls([x, y, read, y_retry]) == [x[:5], read[:5], y_retry[:5]]
    assert _without_retried_stalls([y, x, read, x_retry]) == [y[:5], read[:5], x_retry[:5]]


def test_an_identical_resend_retires_a_deferral_with_no_tool_identity() -> None:
    from kiro_crew.llm_helpers import _without_retried_stalls

    x = ("Write x.md", False, False, "", False, "fp-x", True, "unidentified:1")
    x_retry = ("Write x.md", True, False, "", False, "fp-x", False, "unidentified:2")
    other = ("Write y.md", True, False, "", False, "fp-y", False, "unidentified:3")
    assert _without_retried_stalls([x, x_retry]) == [x_retry[:5]]
    assert _without_retried_stalls([x, other]) == [x[:5], other[:5]]


@pytest.mark.asyncio
async def test_a_deferral_followed_only_by_another_tool_is_still_counted() -> None:
    """The guard holds a write back until a read in its batch returns; the read
    is approved and the write is never sent again, so the run lost it."""
    provider = _Provider(
        refused={"r1"},
        deferred={"r1"},
        events=[_event("r1", tool="send_message"), _event("r2", tool="memory_recall")],
    )
    tally = await _run_cron_turn(provider)
    assert provider.approved == ["r2"]
    assert (tally.approved, tally.unresolved, tally.refused) == (1, 1, 0)
    assert [title for title, _rule in tally.unresolved_calls] == [
        "@\u200bkirocrew-core/send_message"
    ]


@pytest.mark.asyncio
async def test_a_deferral_followed_by_another_harness_tool_id_is_still_counted() -> None:
    """claude-agent-acp names a built-in only in its tool id, so an approved
    Bash write is not taken as the resend of a deferred Write."""
    events = [
        LLMEvent(
            kind=EVENT_PERMISSION_REQUEST,
            title=tool,
            request_id=request_id,
            tool_kind=kind,
            tool_input=json.dumps(params),
            harness_tool_id=f"claude#{tool}",
            is_shell=tool == "Bash",
        )
        for request_id, tool, kind, params in (
            ("r1", "Write", "edit", {"file_path": "b.md", "content": "x"}),
            ("r2", "Bash", "execute", {"command": "git commit -am x"}),
        )
    ]
    provider = _Provider(refused={"r1"}, deferred={"r1"}, events=events)
    tally = await _run_cron_turn(provider)
    assert provider.approved == ["r2"]
    assert (tally.approved, tally.unresolved, tally.refused) == (1, 1, 0)


def test_an_install_write_prefix_keys_a_shell_write_apart_from_a_read() -> None:
    """``hooks.batch_write_guard_commands`` makes the guard defer a shell call
    its own table reads as a read, so the resend key classes it the same way."""
    import functools

    from kiro_crew.acp.batch_guard import classify
    from kiro_crew.llm_helpers import _requested_tool

    def shell(command: str) -> LLMEvent:
        return LLMEvent(
            kind=EVENT_PERMISSION_REQUEST,
            title="Running a command",
            tool_kind="execute",
            tool_input=json.dumps({"command": command}),
            tool_name="execute_bash",
            is_shell=True,
        )

    write, read = shell("mytool deploy abc1234def"), shell("cat status.txt")
    assert _requested_tool(write, classify) == _requested_tool(read, classify)
    with_prefix = functools.partial(classify, extra_write_commands=("mytool",))
    assert _requested_tool(write, with_prefix) != _requested_tool(read, with_prefix)


@pytest.mark.asyncio
async def test_a_deferral_never_retried_is_still_counted() -> None:
    provider = _Provider(refused={"r1"}, deferred={"r1"}, events=[_event("r1")])
    tally = await _run_cron_turn(provider)
    assert (tally.approved, tally.unresolved, tally.refused) == (0, 1, 0)


@pytest.mark.asyncio
async def test_a_transport_floor_refusal_is_still_a_security_block() -> None:
    provider = _Provider(refused={"r1"}, deferred=set(), events=[_event("r1"), _event("r2")])
    tally = await _run_cron_turn(provider)
    assert tally.refused == 1
    assert [title for title, _rule in tally.refused_calls] == ["@\u200bkirocrew-core/artifact_list"]
    assert tally.partially_blocked


async def _resolve_one(provider: _Provider, policy: ToolApprovalPolicy, hooks=None) -> dict:
    stub, rows = _sel_rows()
    decisions: list[tuple[str, str, str]] = []
    with patch.object(sel_mod, "sel", lambda: stub):
        approved = await _resolve_permission(
            provider,  # type: ignore[arg-type]
            _event("r1"),
            policy,
            hooks,
            on_decision=lambda o, m, r, _t: decisions.append((o, m, r)),
        )
    assert approved is False
    assert len(rows) == 1, rows
    assert decisions == [(rows[0]["outcome"], rows[0]["metadata"]["mechanism"], "")]
    return rows[0]


def _auto_approving_hooks() -> MagicMock:
    hooks = MagicMock()
    hooks.on_tool_call = MagicMock(return_value=ToolHookResult.auto_approve())
    hooks.effective_denied_regexes = MagicMock(return_value=[])
    return hooks


@pytest.mark.asyncio
@pytest.mark.parametrize("hook_granted", [False, True], ids=["default", "hook_grant"])
async def test_the_audit_row_names_the_guard_not_the_floor(hook_granted: bool) -> None:
    provider = _Provider(refused={"r1"}, deferred={"r1"}, events=[])
    if hook_granted:
        row = await _resolve_one(provider, ToolApprovalPolicy.HOOK_BASED, _auto_approving_hooks())
    else:
        row = await _resolve_one(provider, ToolApprovalPolicy.AUTO_APPROVE)
    assert row["outcome"] == "rejected_batch_guard"
    assert row["metadata"]["mechanism"] == "batch_write_guard"


@pytest.mark.asyncio
@pytest.mark.parametrize("hook_granted", [False, True], ids=["default", "hook_grant"])
async def test_a_floor_refusal_keeps_the_transport_floor_row(hook_granted: bool) -> None:
    provider = _Provider(refused={"r1"}, deferred=set(), events=[])
    if hook_granted:
        row = await _resolve_one(provider, ToolApprovalPolicy.HOOK_BASED, _auto_approving_hooks())
    else:
        row = await _resolve_one(provider, ToolApprovalPolicy.AUTO_APPROVE)
    assert row["outcome"] == "rejected_transport_floor"
    assert row["metadata"]["mechanism"] == "always_deny_transport"
