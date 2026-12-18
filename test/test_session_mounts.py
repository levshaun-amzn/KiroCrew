"""A conversation's own folders and sandbox level (``session_mounts``).

The rules a workspace is judged by, the registry the launch reads, the launch's
resolver, the pool and chat-sharing bypasses, the internal-route refusal, and the two
routes: ``POST /v1/conversations`` stores ``crew`` and every turn of the conversation
runs bound to it. A conversation without ``crew`` is checked to run as before.
"""

from __future__ import annotations

import json
import os
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock, Mock

import pytest
import pytest_asyncio
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from chat_test_helpers import _make_state
from test_crew_api_grant_turn import BOT, GRANT, ROSTER, _Turn
from test_crew_api_responses import _hermetic_home  # noqa: F401 -- autouse, by import

from kiro_crew import session_mounts
from kiro_crew.config.paths import config_dir
from kiro_crew.dashboard import crew_api_conversations, crew_api_grant_turn
from kiro_crew.dashboard import crew_api_responses as responses
from kiro_crew.dashboard import local_authorization as la
from kiro_crew.dashboard.chat_utils import session_key_for
from kiro_crew.dashboard.crew_api_conversations import CONVERSATIONS_KEY, Caller
from kiro_crew.dashboard.crew_api_scopes import CREDENTIAL_KEY
from kiro_crew.dashboard.local_authorization import KIND_INSTALLED, KIND_LOCAL, LocalCredential
from kiro_crew.dashboard.routes import crew_api
from kiro_crew.sandbox_tiers import app_backend_secret_mask_targets
from kiro_crew.session_mounts import Mount, SessionWorkspace, WorkspaceRefused


@pytest.fixture(autouse=True)
def _empty_registry():
    session_mounts._BOUND.clear()
    yield
    session_mounts._BOUND.clear()


@pytest.fixture
def root(tmp_path) -> str:
    base = tmp_path.resolve() / "app-data"
    for name in ("proj-a", "proj-b", "lib", "lib/inner"):
        (base / name).mkdir(parents=True)
    return str(base)


def _refused(code: str, *args: Any, **kwargs: Any) -> None:
    with pytest.raises(WorkspaceRefused) as caught:
        session_mounts.check_workspace(*args, **kwargs)
    assert caught.value.code == code, caught.value.message


# ── the rules ───────────────────────────────────────────────────────────────


def test_a_workspace_opens_only_mounts_inside_a_root(root) -> None:
    a, lib = os.path.join(root, "proj-a"), os.path.join(root, "lib")
    workspace = session_mounts.check_workspace(
        [{"path": lib}, {"path": a, "access": "read_write"}], None, [root]
    )
    assert workspace.roots == (root,)
    assert workspace.mounts == (Mount(lib, False), Mount(a, True))
    # The default working directory is the first mount it may write in.
    assert workspace.workdir == a
    assert session_mounts.served(workspace) == {
        "sandbox": "strict",
        "mounts": [
            {"path": lib, "access": "read"},
            {"path": a, "access": "read_write"},
        ],
        "workdir": a,
    }


def test_the_working_directory_must_be_a_mount_or_inside_one(root) -> None:
    lib = os.path.join(root, "lib")
    inner = os.path.join(lib, "inner")
    assert session_mounts.check_workspace([{"path": lib}], inner, [root]).workdir == inner
    _refused("invalid_request", [{"path": lib}], os.path.join(root, "proj-b"), [root])


@pytest.mark.parametrize(
    "path, code",
    [
        ("relative/proj-a", "invalid_request"),
        ("{root}/proj-a/../proj-b", "invalid_request"),
        ("{root}/proj-a/", "invalid_request"),
        ("{root}/missing", "mount_not_found"),
        ("{root}", "mount_outside_grant"),
        ("{outside}", "mount_outside_grant"),
    ],
)
def test_a_mount_path_is_taken_only_as_written(root, tmp_path, path, code) -> None:
    outside = tmp_path / "outside"
    outside.mkdir()
    given = path.format(root=root, outside=outside.resolve())
    _refused(code, [{"path": given}], None, [root])


def test_a_mount_through_a_link_is_refused(root, tmp_path) -> None:
    secret = tmp_path / "secret"
    secret.mkdir()
    os.symlink(secret, os.path.join(root, "link"))
    _refused("mount_is_link", [{"path": os.path.join(root, "link")}], None, [root])
    # A link above the mount is a link too.
    os.symlink(os.path.join(root, "lib"), os.path.join(root, "lib-link"))
    _refused("mount_is_link", [{"path": os.path.join(root, "lib-link", "inner")}], None, [root])


def test_a_root_through_a_link_gives_no_mount(root, tmp_path) -> None:
    os.symlink(root, tmp_path / "root-link")
    _refused(
        "mount_is_link",
        [{"path": os.path.join(root, "lib")}],
        None,
        [str(tmp_path / "root-link")],
    )


def test_a_path_this_host_cannot_name_is_a_bad_request(root) -> None:
    _refused("invalid_request", [{"path": root + "/bad\ud800"}], None, [root])


def test_mounts_never_nest_and_never_hold_a_hidden_folder(root) -> None:
    lib = os.path.join(root, "lib")
    _refused("invalid_request", [{"path": lib}, {"path": os.path.join(lib, "inner")}], None, [root])
    _refused("invalid_request", [{"path": lib}, {"path": lib}], None, [root])
    _refused(
        "mount_forbidden", [{"path": lib}], None, [root], forbidden=[os.path.join(lib, "inner")]
    )
    _refused(
        "mount_forbidden", [{"path": os.path.join(lib, "inner")}], None, [root], forbidden=[lib]
    )


@pytest.mark.parametrize(
    "mounts",
    [[], "x", [{"path": "/x", "access": "write"}], [{"path": "/x", "mode": "read"}], ["/x"]],
)
def test_a_malformed_mount_list_is_refused(root, mounts) -> None:
    _refused("invalid_request", mounts, None, [root])


def test_no_root_gives_no_mount(root) -> None:
    _refused("workspace_not_granted", [{"path": os.path.join(root, "lib")}], None, [])


def test_a_kept_workspace_reads_back_whole_or_not_at_all(root) -> None:
    workspace = session_mounts.check_workspace(
        [{"path": os.path.join(root, "proj-a"), "access": "read_write"}], None, [root]
    )
    kept = json.loads(json.dumps(session_mounts.to_record(workspace)))
    assert session_mounts.from_record(kept) == workspace
    assert session_mounts.from_record(session_mounts.to_record(SessionWorkspace())) == (
        SessionWorkspace()
    )
    for damaged in (
        {**kept, "tier": "standard"},
        {**kept, "extra": 1},
        {**kept, "roots": []},
        {**kept, "workdir": ""},
        {**kept, "mounts": [{"path": "/x", "access": "write"}]},
    ):
        with pytest.raises(ValueError):
            session_mounts.from_record(damaged)


def test_a_turn_rechecks_the_workspace_against_the_grant_now(root) -> None:
    a = os.path.join(root, "proj-a")
    workspace = session_mounts.check_workspace([{"path": a}], None, [root])
    session_mounts.recheck(workspace, [root])
    with pytest.raises(WorkspaceRefused) as gone:
        session_mounts.recheck(workspace, [])
    assert gone.value.code == "workspace_not_granted"
    os.rename(a, a + "-moved")
    os.symlink(a + "-moved", a)
    with pytest.raises(WorkspaceRefused) as swapped:
        session_mounts.recheck(workspace, [root])
    assert swapped.value.code == "mount_is_link"
    # The tier alone needs no folder.
    session_mounts.recheck(SessionWorkspace(), [])


# ── the registry and the launch ───────────────────────────────────────────────


def test_a_bound_session_raises_its_tier_and_never_lowers_it() -> None:
    session_mounts.bind("dashboard:resp-g-1", SessionWorkspace())
    assert session_mounts.raised_tier("dashboard:resp-g-1", "standard") == "strict"
    assert session_mounts.raised_tier("dashboard:resp-g-1", "off") == "strict"
    assert session_mounts.raised_tier("dashboard:other", "standard") == "standard"
    with pytest.raises(ValueError):
        session_mounts.bind("dashboard:resp-g-1", SessionWorkspace())
    session_mounts.unbind("dashboard:resp-g-1")
    assert not session_mounts.confined("dashboard:resp-g-1")


def test_the_launch_masks_hide_roots_and_pin_each_mount(root) -> None:
    a, lib = os.path.join(root, "proj-a"), os.path.join(root, "lib")
    workspace = session_mounts.check_workspace(
        [{"path": a, "access": "read_write"}, {"path": lib}], None, [root]
    )
    session_mounts.bind("k", workspace)
    masks = session_mounts.launch_masks("k")
    assert masks is not None
    assert (masks.hidden[0], masks.writable, masks.readonly) == (root, (a,), (lib,))
    assert masks.tier == "strict"
    # The gateway's internal-API secret files are hidden too.
    assert set(masks.hidden) - {root} <= set(app_backend_secret_mask_targets())
    secret = config_dir() / ".local_secret"
    secret.parent.mkdir(parents=True, exist_ok=True)
    secret.write_text("internal", encoding="utf-8")
    again = session_mounts.launch_masks("k")
    assert again is not None and str(secret) in again.hidden
    assert masks.ids == tuple((p, os.lstat(p).st_dev, os.lstat(p).st_ino) for p in (a, lib))
    assert session_mounts.launch_masks("unbound") is None
    os.rename(lib, lib + "-moved")
    os.symlink(lib + "-moved", lib)
    with pytest.raises(WorkspaceRefused):
        session_mounts.launch_masks("k")


def test_the_launch_resolver_refuses_a_tier_below_strict(root, monkeypatch) -> None:
    from kiro_crew.acp import launch
    from kiro_crew.acp.launch import SessionMaskRefused, resolve_workspace_masks
    from kiro_crew.platform.interfaces import SpawnIdentity

    monkeypatch.setattr("kiro_crew.sandbox.credential_mask_applies", lambda mode: True)
    monkeypatch.setattr("kiro_crew.sandbox.effective_sandbox_mode", lambda mode: mode)
    identity = SpawnIdentity(session_key="k")
    assert resolve_workspace_masks(identity, "standard") is None
    session_mounts.bind("k", SessionWorkspace())
    with pytest.raises(SessionMaskRefused):
        resolve_workspace_masks(identity, "standard")
    masks = resolve_workspace_masks(identity, "strict")
    assert masks is not None and masks.hidden == ()
    monkeypatch.setattr("kiro_crew.sandbox.credential_mask_applies", lambda mode: False)
    with pytest.raises(SessionMaskRefused):
        resolve_workspace_masks(identity, "strict")
    assert launch.resolve_workspace_masks is resolve_workspace_masks


def test_a_bound_session_takes_no_pooled_and_no_shared_process() -> None:
    from kiro_crew.acp.chat_runtime_sharing import chat_sharing_ineligible_reason
    from kiro_crew.agent_sdk.backends import ACP_BACKEND_CODEX
    from kiro_crew.session_allocation_parts.cold_start_reads import _session_masks_need_cold_start

    def reason() -> str:
        return chat_sharing_ineligible_reason(
            session_key="dashboard:resp-g-2",
            memory_mode="persistent",
            sharing_enabled=True,
            backend=ACP_BACKEND_CODEX,
            member_context=False,
            harness_enabled=True,
        )

    assert reason() != "session_workspace"
    session_mounts.bind("dashboard:resp-g-2", SessionWorkspace())
    assert _session_masks_need_cold_start("dashboard:resp-g-2") is True
    assert reason() == "session_workspace"


@pytest.mark.parametrize("configured", ["auto", "strict"])
def test_the_provider_factory_starts_a_bound_session_at_strict(configured) -> None:
    from kiro_crew.agent_sdk.backends import ACP_BACKEND_KIRO
    from kiro_crew.config.loader import KiroCrewConfig

    cfg = KiroCrewConfig()
    cfg.agent.acp_backend = ACP_BACKEND_KIRO
    cfg.agent.sandbox = configured
    factory = cfg.create_provider_factory()
    unbound = factory(session_key="test:unbound", agent="")
    assert unbound.client._sandbox_mode == configured
    session_mounts.bind("test:bound", SessionWorkspace())
    bound = factory(session_key="test:bound", agent="")
    assert bound.client._sandbox_mode == "strict"


# ── the internal routes ───────────────────────────────────────────────────────

SECRET = "internal-secret-for-mounts"


def _internal(path: str, session_key: str):
    req = MagicMock(spec=web.Request)
    req.path = path
    req.method = "POST"
    req.query = {}
    req.cookies = {}
    req.remote = "127.0.0.1"
    req.headers = {"X-Internal-Secret": SECRET, "X-Session-Key": session_key}
    store: dict = {"peer_verified": True}
    req.__setitem__.side_effect = store.__setitem__
    req.__getitem__.side_effect = store.__getitem__
    req.__contains__.side_effect = store.__contains__
    req.get.side_effect = store.get
    state = MagicMock()
    state._slots = {}
    state.crons._jobs = None
    state.subagents._agents = None
    req.app = {"state": state}
    return req


async def _ok(request: web.Request) -> web.Response:
    return web.Response(text="ok")


@pytest.mark.asyncio
@pytest.mark.parametrize("path", ["/api/spawn", "/api/workflows/run", "/api/crons"])
async def test_a_bound_session_reaches_no_internal_route(path) -> None:
    from kiro_crew.dashboard.token_auth import token_auth_middleware

    mw = token_auth_middleware(
        internal_paths=frozenset({path, "/api/session-keepalive"}), internal_secret=SECRET
    )
    assert (await mw(_internal(path, "dashboard:resp-g-3"), _ok)).status == 200
    session_mounts.bind("dashboard:resp-g-3", SessionWorkspace())
    refused = await mw(_internal(path, "dashboard:resp-g-3"), _ok)
    assert refused.status == 403
    assert json.loads(refused.body)["code"] == "workspace_session_refused"
    # Another session is not touched, and the bound one keeps its keepalive.
    assert (await mw(_internal(path, "dashboard:other"), _ok)).status == 200
    keepalive = await mw(_internal("/api/session-keepalive", "dashboard:resp-g-3"), _ok)
    assert keepalive.status == 200


# ── the routes ────────────────────────────────────────────────────────────────

APP = "factory"


@web.middleware
async def _identity(request: web.Request, handler: Any) -> web.StreamResponse:
    """Stands in for token auth: an installed App's grant, a local grant, or the owner."""
    kind = request.headers.get("X-Test-Kind")
    if kind is None:
        request["user"] = "owner"
        request["app"] = ""
        return await handler(request)
    request["user"] = f"app:{GRANT}"
    request["app"] = f"local-grant:{GRANT}"
    request["is_dashboard_user"] = False
    request[CREDENTIAL_KEY] = LocalCredential(
        client_id=APP,
        grant_id=GRANT,
        scopes=frozenset({"responses:write", "bots:chat", "conversations:read"}),
        namespace="default",
        kind=kind,
        app=APP if kind == KIND_INSTALLED else "",
    )
    return await handler(request)


INSTALLED = {"X-Test-Kind": KIND_INSTALLED}
LOCAL = {"X-Test-Kind": KIND_LOCAL}


class _Recording(_Turn):
    """A turn that also reads, while it runs, what its session is bound to."""

    def __init__(self) -> None:
        super().__init__()
        self.bound: list[SessionWorkspace | None] = []

    async def __call__(self, state: Any, slot: Any, message: str, **kwargs: Any) -> None:
        self.bound.append(session_mounts.workspace_of(session_key_for(slot.key, "")))
        self.project = slot.project
        await super().__call__(state, slot, message, **kwargs)


@pytest_asyncio.fixture
async def client(tmp_path, monkeypatch, root):
    audit = Mock(spec=["log_api_access", "log_tool_invocation"])
    monkeypatch.setattr("kiro_crew.sel.sel", lambda: audit)
    monkeypatch.setattr(responses, "sel", lambda: audit)
    monkeypatch.setattr(crew_api_conversations, "sel", lambda: audit)
    monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
    monkeypatch.setattr("kiro_crew.apps.manager_records.app_data_dir", lambda name: root)
    monkeypatch.setattr("kiro_crew.sandbox.credential_mask_applies", lambda mode: True)
    grants = Mock(spec=["bots_a_turn_may_run", "memory_setting"])
    grants.bots_a_turn_may_run.side_effect = lambda grant_id, now_is: [BOT]
    grants.memory_setting.return_value = "read"
    monkeypatch.setattr(la, "gateway_local_authorization", lambda: grants)
    monkeypatch.setattr(crew_api_grant_turn, "_bot_identities", lambda cfg: dict(ROSTER))
    monkeypatch.setattr(crew_api_grant_turn.KiroCrewConfig, "load", lambda: object())
    state = _make_state(tmp_path)
    state.broadcast_ws = MagicMock()
    state.push_slots_update = MagicMock()
    state.owner_id = "owner"

    async def _models() -> list[dict[str, Any]]:
        return [{"id": BOT}]

    async def _signed_in(*_args: Any, **_kwargs: Any) -> bool:
        return False

    monkeypatch.setattr(responses, "usable_models_off_loop", _models)
    monkeypatch.setattr(responses, "rerun_signs_in_via_kiro_cli", _signed_in)
    turn = _Recording()
    monkeypatch.setattr(responses, "_run_chat", turn)
    app = web.Application(middlewares=[_identity])
    app["state"] = state
    crew_api.register(app)
    async with TestClient(TestServer(app)) as test_client:
        test_client.turn = turn
        yield test_client


async def _make(client, crew: Any, headers: dict[str, str] = INSTALLED):
    response = await client.post("/v1/conversations", json={"crew": crew}, headers=headers)
    return response.status, await response.json()


@pytest.mark.asyncio
async def test_an_app_runs_every_turn_of_its_conversation_in_its_own_folders(client, root) -> None:
    a = os.path.join(root, "proj-a")
    status, made = await _make(client, {"mounts": [{"path": a, "access": "read_write"}]})
    assert status == 200, made
    assert made["crew"]["sandbox"] == "strict"
    assert made["crew"]["mounts"] == [{"path": a, "access": "read_write"}]
    assert made["crew"]["workdir"] == a
    read = await client.get(f"/v1/conversations/{made['id']}", headers=INSTALLED)
    assert (await read.json())["crew"]["workdir"] == a

    response = await client.post(
        "/v1/responses",
        json={"model": BOT, "input": "patch it", "conversation": made["id"]},
        headers=INSTALLED,
    )
    assert response.status == 200, await response.json()
    bound = client.turn.bound[-1]
    assert bound is not None and bound.workdir == a and bound.roots == (root,)
    assert client.turn.project == a
    # Unbound once the turn is over.
    assert session_mounts._BOUND == {}


@pytest.mark.asyncio
async def test_a_conversation_without_crew_runs_as_before(client) -> None:
    response = await client.post("/v1/conversations", json={}, headers=INSTALLED)
    made = await response.json()
    assert response.status == 200 and "sandbox" not in made["crew"]
    record = client.app[CONVERSATIONS_KEY].load(made["id"], Caller(GRANT))
    assert crew_api_conversations.WORKSPACE_FIELD not in record
    response = await client.post(
        "/v1/responses",
        json={"model": BOT, "input": "hi", "conversation": made["id"]},
        headers=INSTALLED,
    )
    assert response.status == 200
    assert client.turn.bound == [None]
    assert not client.turn.project


@pytest.mark.asyncio
async def test_any_caller_may_ask_for_the_strict_tier_alone(client) -> None:
    for headers in (INSTALLED, LOCAL, {}):
        status, made = await _make(client, {"sandbox": "strict"}, headers)
        assert status == 200, made
        assert made["crew"]["sandbox"] == "strict" and "mounts" not in made["crew"]


@pytest.mark.asyncio
async def test_mounts_need_a_grant_that_gives_folders(client, root) -> None:
    mount = [{"path": os.path.join(root, "proj-a")}]
    for headers in (LOCAL, {}):
        status, body = await _make(client, {"mounts": mount}, headers)
        assert (status, body["error"]["code"]) == (403, "workspace_not_granted")


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "crew, status, code",
    [
        ({"sandbox": "standard"}, 400, "invalid_request"),
        ({}, 400, "invalid_request"),
        ({"workdir": "/x"}, 400, "invalid_request"),
        ({"sandbox": "strict", "network": "off"}, 400, "invalid_request"),
        ({"mounts": [{"path": "/etc"}]}, 403, "mount_outside_grant"),
    ],
)
async def test_a_wrong_crew_makes_nothing(client, crew, status, code) -> None:
    got, body = await _make(client, crew)
    assert (got, body["error"]["code"]) == (status, code)
    assert client.app[CONVERSATIONS_KEY].listed(Caller(GRANT)) == []


@pytest.mark.asyncio
async def test_a_retry_answers_as_the_first_request_whatever_the_folders_are_now(
    client, root
) -> None:
    a = os.path.join(root, "proj-a")
    body = {"crew": {"mounts": [{"path": a}]}}
    headers = {**INSTALLED, "Idempotency-Key": "make-proj-a"}
    first = await client.post("/v1/conversations", json=body, headers=headers)
    made = await first.json()
    assert first.status == 200, made
    os.rmdir(a)
    again = await client.post("/v1/conversations", json=body, headers=headers)
    assert (again.status, (await again.json())["id"]) == (200, made["id"])


@pytest.mark.asyncio
async def test_a_host_that_cannot_sandbox_makes_nothing(client, monkeypatch) -> None:
    monkeypatch.setattr("kiro_crew.sandbox.credential_mask_applies", lambda mode: False)
    got, body = await _make(client, {"sandbox": "strict"})
    assert (got, body["error"]["code"]) == (422, "capability_unavailable")


@pytest.mark.asyncio
async def test_a_turn_never_takes_crew_itself(client, root) -> None:
    response = await client.post(
        "/v1/responses",
        json={"model": BOT, "input": "x", "crew": {"sandbox": "strict"}},
        headers=INSTALLED,
    )
    assert response.status == 400
    assert (await response.json())["error"]["code"] == "unsupported_parameter"


@pytest.mark.asyncio
async def test_a_turn_is_refused_when_its_folder_changed(client, root, monkeypatch) -> None:
    a = os.path.join(root, "proj-a")
    _status, made = await _make(client, {"mounts": [{"path": a}]})
    os.rename(a, a + "-moved")
    os.symlink(a + "-moved", a)
    response = await client.post(
        "/v1/responses",
        json={"model": BOT, "input": "x", "conversation": made["id"]},
        headers=INSTALLED,
    )
    assert response.status == 409
    assert (await response.json())["error"]["code"] == "mount_is_link"
    assert client.turn.bound == []


@pytest.mark.asyncio
async def test_a_turn_is_refused_when_the_grant_no_longer_gives_the_folder(
    client, root, monkeypatch
) -> None:
    _status, made = await _make(client, {"mounts": [{"path": os.path.join(root, "proj-a")}]})
    monkeypatch.setattr(crew_api_conversations, "workspace_roots", lambda credential: ())
    monkeypatch.setattr(responses, "workspace_roots", lambda credential: ())
    response = await client.post(
        "/v1/responses",
        json={"model": BOT, "input": "x", "conversation": made["id"]},
        headers=INSTALLED,
    )
    assert response.status == 403
    assert (await response.json())["error"]["code"] == "workspace_not_granted"


@pytest.mark.asyncio
async def test_a_turn_whose_mount_now_holds_a_hidden_folder_is_forbidden(
    client, root, monkeypatch
) -> None:
    a = os.path.join(root, "proj-a")
    _status, made = await _make(client, {"mounts": [{"path": a}]})
    monkeypatch.setattr(responses, "workspace_forbidden", lambda credential: (a,))
    response = await client.post(
        "/v1/responses",
        json={"model": BOT, "input": "x", "conversation": made["id"]},
        headers=INSTALLED,
    )
    assert response.status == 403
    assert (await response.json())["error"]["code"] == "mount_forbidden"


def test_a_record_with_a_damaged_workspace_is_set_aside(tmp_path) -> None:
    store = crew_api_conversations.ConversationStore(directory=tmp_path / "records")
    made = store.create({}, Caller(GRANT), workspace=SessionWorkspace())
    path = store._path(made["id"])
    raw = json.loads(path.read_text())
    raw[crew_api_conversations.WORKSPACE_FIELD]["tier"] = "standard"
    path.write_text(json.dumps(raw))
    assert store.load(made["id"], Caller(GRANT)) is None


def test_an_installed_apps_grant_gives_its_data_directory(tmp_path, monkeypatch) -> None:
    data = tmp_path / "apps" / APP / "data"
    data.mkdir(parents=True)
    monkeypatch.setattr("kiro_crew.apps.manager_records.app_data_dir", lambda name: data)
    installed = SimpleNamespace(kind=KIND_INSTALLED, app=APP)
    assert crew_api_conversations.workspace_roots(installed) == (str(data.resolve()),)
    assert crew_api_conversations.workspace_roots(SimpleNamespace(kind=KIND_LOCAL, app="")) == ()
    assert crew_api_conversations.workspace_roots(None) == ()


def test_the_data_homes_hidden_leaves_are_forbidden(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr("kiro_crew.config.paths.config_dir", lambda: tmp_path)
    monkeypatch.setattr(
        "kiro_crew.apps.credential_masks.declared_crew_leaves_for",
        lambda app, builtin: (f"apps/{app}/data/token.json",),
    )
    forbidden = crew_api_conversations.workspace_forbidden(SimpleNamespace(app=APP))
    real = str(tmp_path.resolve())
    assert os.path.join(real, "apps", APP, "data", "token.json") in forbidden
    assert os.path.join(real, "apps", "aws-control", "data") in forbidden
