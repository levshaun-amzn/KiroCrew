"""Crew's own engine keeps the confinement kiro-cli's sandbox gave the relay it replaces.

On macOS with kiro-cli's internal sandbox switched on, the KAS relay ran inside
kiro-cli's seatbelt whatever ``agent.sandbox`` said, ``"off"`` included. Crew's own
engine runs no kiro-cli, so an ``"off"`` session is wrapped at Crew's default tier
instead of running with no OS sandbox. Decided per spawn, never written to a file;
every other tier, platform and switch state keeps the session's own tier. Both
launch drivers read the plan's tier.
"""

from __future__ import annotations

import ast
import inspect
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from kiro_crew.acp import kas_bundle
from kiro_crew.acp.harness import kas as kas_harness
from kiro_crew.acp.harness import kas_base_route
from kiro_crew.acp.harness.base import SpawnContext
from kiro_crew.acp.harness.kas import (
    KIRO_CLI_CONFINEMENT_CARRIED_MODE,
    KasHarness,
    kiro_cli_confinement_carried_mode,
)


@pytest.fixture(autouse=True)
def _relay_era_route_was_the_relay(_floor_monkeypatch: pytest.MonkeyPatch) -> None:
    """The host-dependent probes of the relay-era route answer "the relay ran".

    A kiro-cli is found, signed in, with no Crew sign-in or vault identity; the
    config, preview, Bot pin and engine-ran marker rules read the real per-test
    data home. Tests of a single rule flip one probe.
    """
    _floor_monkeypatch.setattr(kas_base_route, "_crew_signed_in", lambda: False)
    _floor_monkeypatch.setattr(
        kas_base_route, "_kiro_bin", lambda _env, _home: (True, "/opt/kiro-cli")
    )
    _floor_monkeypatch.setattr(kas_base_route, "_vault_holds_identity", lambda: False)
    _floor_monkeypatch.setattr(kas_base_route, "_kiro_cli_signed_out", lambda _env, _home: False)


def _installed(tmp_path: Path) -> kas_bundle.InstalledKasBundle:
    home = tmp_path / "engine"
    (home / "bin").mkdir(parents=True)
    node = home / "bin" / "node"
    node.write_text("#!/bin/sh\n", encoding="utf-8")
    server = home / "acp-server.js"
    server.write_text("// engine\n", encoding="utf-8")
    return kas_bundle.InstalledKasBundle(
        version="0.0.0-test",
        node_version="22.0.0",
        root=home,
        node_bin=node,
        acp_server=server,
        bundled=False,
    )


#: kiro-cli's settings file contents, through the REAL reader (no stub): what the
#: launcher's ``optBoolean("sandbox", false)`` reads, and whether the engine then
#: takes Crew's tier. ``None`` writes no file; ``_UNREADABLE`` writes an explicit
#: off the reader then fails to read (an injected ``PermissionError`` in its own read,
#: the same on every OS, unlike file modes).
_UNREADABLE = object()
_SETTINGS = [
    # Every spelling kiro-cli reads as on, and doubts it may read as on: carried.
    ('{"sandbox": true}', True),
    ('{"sandbox": "true"}', True),
    ('{"sandbox": "TRUE"}', True),
    ('{"sandbox": "True"}', True),
    ('{"sandbox": true}\n{"sandbox": false}\n', True),
    # The launcher's parser is lenient: an unquoted TRUE or a trailing comma it may
    # read as on, where Crew's strict parse fails and its other reader says off.
    ('{"sandbox": TRUE}', True),
    ('{"sandbox": true,}', True),
    ("{sandbox: true}", True),
    ('{"sandbox": false, "sandbox": true}', True),
    ('["sandbox"]', True),
    ('{"sandbox": 1}', True),
    ('{"sandbox": null}', True),
    (_UNREADABLE, True),
    # A definite off as kiro-cli reads it: its default is off (optBoolean(.., false)).
    (None, False),
    ("{}", False),
    ('{"other": true}', False),
    ('{"sandbox": false}', False),
    ('{"sandbox": "false"}', False),
    ('{"sandbox": "FALSE"}', False),
]


def _settings(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, content: object) -> None:
    path = tmp_path / "settings" / "amazon-internal.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    if content is _UNREADABLE:
        path.write_text('{"sandbox": false}', encoding="utf-8")

        def refused(_path: str, **_kwargs: object) -> str:
            raise PermissionError(13, "Permission denied", _path)

        monkeypatch.setattr("kiro_crew.hooks.safe_read_file", refused)
    elif content is not None:
        path.write_text(str(content), encoding="utf-8")
    monkeypatch.setattr("kiro_crew.sandbox._KIRO_INTERNAL_SETTINGS_PATH", str(path))


def _platform(monkeypatch: pytest.MonkeyPatch, platform: str) -> None:
    # The harness module's own ``sys`` only, so nothing else on this host changes.
    monkeypatch.setattr(kas_harness, "sys", SimpleNamespace(platform=platform))


def _launch_tier(plan_mode: str | None, session_mode: str) -> str:
    """The tier both launch drivers hand ``LaunchRequest`` (pinned below by AST)."""
    return plan_mode or session_mode


@pytest.mark.parametrize(
    ("content", "carried"),
    _SETTINGS,
    ids=[f"{i}-{'carried' if c else 'kept'}" for i, (_x, c) in enumerate(_SETTINGS)],
)
def test_the_real_reader_fails_closed(monkeypatch, tmp_path, content, carried) -> None:
    _platform(monkeypatch, "darwin")
    _settings(monkeypatch, tmp_path, content)
    mode = kiro_cli_confinement_carried_mode("off")
    assert mode == (KIRO_CLI_CONFINEMENT_CARRIED_MODE if carried else None)
    assert _launch_tier(mode, "off") == ("auto" if carried else "off")


@pytest.mark.parametrize("error", [PermissionError, OSError], ids=["EACCES", "EIO"])
def test_a_failed_lookup_is_not_absence(monkeypatch, tmp_path, error) -> None:
    """Only a missing entry is absence: any other ``lstat`` failure carries the tier."""
    import os

    _platform(monkeypatch, "darwin")
    _settings(monkeypatch, tmp_path, None)
    real_lstat = os.lstat
    target = str(tmp_path / "settings" / "amazon-internal.json")

    def failing(path, *args, **kwargs):
        if os.fspath(path) == target:
            raise error(13 if error is PermissionError else 5, "lookup failed", target)
        return real_lstat(path, *args, **kwargs)

    monkeypatch.setattr(os, "lstat", failing)
    assert kiro_cli_confinement_carried_mode("off") == KIRO_CLI_CONFINEMENT_CARRIED_MODE


def test_a_missing_parent_is_absence(monkeypatch, tmp_path) -> None:
    _platform(monkeypatch, "darwin")
    blocker = tmp_path / "settings"
    blocker.write_text("a file where the directory would be", encoding="utf-8")
    monkeypatch.setattr(
        "kiro_crew.sandbox._KIRO_INTERNAL_SETTINGS_PATH", str(blocker / "amazon-internal.json")
    )
    assert kiro_cli_confinement_carried_mode("off") is None


def _home_settings(monkeypatch: pytest.MonkeyPatch, home: Path, content: str | None) -> None:
    """kiro-cli's own ``~``-anchored path, read under *home* as ``HOME``."""
    settings = home / ".kiro" / "settings" / "amazon-internal.json"
    if content is not None:
        settings.parent.mkdir(parents=True, exist_ok=True)
        settings.write_text(content, encoding="utf-8")
    monkeypatch.setattr(
        "kiro_crew.sandbox._KIRO_INTERNAL_SETTINGS_PATH", "~/.kiro/settings/amazon-internal.json"
    )
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.delenv("TEST_USER_HOME", raising=False)


@pytest.mark.parametrize(
    ("content", "carried"),
    [('{"sandbox": false}', False), (None, False), ('{"sandbox": true}', True)],
)
def test_the_launchers_home_is_read(monkeypatch, tmp_path, content, carried) -> None:
    """With only ``HOME`` set, the file under it is the one the launcher reads."""
    _platform(monkeypatch, "darwin")
    _home_settings(monkeypatch, tmp_path / "home", content)
    mode = kiro_cli_confinement_carried_mode("off")
    assert mode == (KIRO_CLI_CONFINEMENT_CARRIED_MODE if carried else None)


def test_a_gateway_test_user_home_carries_the_tier(monkeypatch, tmp_path) -> None:
    """The launcher reads ``TEST_USER_HOME`` before ``HOME``: an explicit off under
    ``HOME`` proves nothing about the file it reads, so the tier is carried."""
    _platform(monkeypatch, "darwin")
    _home_settings(monkeypatch, tmp_path / "home", '{"sandbox": false}')
    monkeypatch.setenv("TEST_USER_HOME", str(tmp_path / "other"))
    assert kiro_cli_confinement_carried_mode("off") == KIRO_CLI_CONFINEMENT_CARRIED_MODE


def test_an_unset_home_carries_the_tier(monkeypatch, tmp_path) -> None:
    _platform(monkeypatch, "darwin")
    _home_settings(monkeypatch, tmp_path / "home", None)
    monkeypatch.setenv("HOME", "")
    assert kiro_cli_confinement_carried_mode("off") == KIRO_CLI_CONFINEMENT_CARRIED_MODE


def _agent_env(env: dict[str, str]) -> None:
    """Write ``agent.env`` to the per-test data home's real config file."""
    import json

    from kiro_crew.config.loader import KiroCrewConfig, config_path

    path = config_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"agent": {"env": env}}), encoding="utf-8")
    KiroCrewConfig.load()


@pytest.mark.parametrize(
    ("overlay", "carried"),
    [
        ({"TEST_USER_HOME": "/elsewhere"}, True),
        ({"HOME": "<gateway>"}, False),
        ({"OTHER": "1"}, False),
    ],
    ids=["overlay-test-user-home", "overlay-home-equal", "no-home"],
)
def test_an_agent_env_home_override_carries_the_tier(monkeypatch, tmp_path, overlay, carried):
    """The relay's kiro-cli ran under ``agent.env``, so a home set there could move the
    file it read: an explicit off under the gateway's HOME proves nothing then."""
    home = tmp_path / "home"
    _platform(monkeypatch, "darwin")
    _home_settings(monkeypatch, home, '{"sandbox": false}')
    _agent_env({k: (str(home) if v == "<gateway>" else v) for k, v in overlay.items()})
    mode = kiro_cli_confinement_carried_mode("off")
    assert mode == (KIRO_CLI_CONFINEMENT_CARRIED_MODE if carried else None)


def test_an_agent_env_home_never_reaches_a_spawn(monkeypatch, tmp_path) -> None:
    """``agent.env`` refuses ``HOME`` at load (``AGENT_ENV_DENIED_NAMES``, on main
    too), so the relay's kiro-cli never ran under a configured HOME: the file under
    the gateway's HOME is the one it read."""
    from kiro_crew.config import KiroCrewConfig

    home = tmp_path / "home"
    _platform(monkeypatch, "darwin")
    _home_settings(monkeypatch, home, '{"sandbox": false}')
    _agent_env({"HOME": "/elsewhere"})
    assert "HOME" not in KiroCrewConfig.load().agent.env
    assert kiro_cli_confinement_carried_mode("off") is None


@pytest.mark.parametrize(("value", "overridden"), [("/elsewhere", True), ("<gateway>", False)])
def test_a_different_home_in_the_overlay_is_an_override(monkeypatch, tmp_path, value, overridden):
    """Should the load ever keep ``HOME``, a value other than the gateway's counts."""
    from types import SimpleNamespace as NS

    from kiro_crew import sandbox_delegation
    from kiro_crew.config import KiroCrewConfig

    home = str(tmp_path / "home")
    monkeypatch.delenv("TEST_USER_HOME", raising=False)
    env = {"HOME": home if value == "<gateway>" else value}
    monkeypatch.setattr(KiroCrewConfig, "load", classmethod(lambda cls: NS(agent=NS(env=env))))
    assert sandbox_delegation._home_overridden(home) is overridden


def test_an_unreadable_config_carries_the_tier(monkeypatch, tmp_path) -> None:
    from kiro_crew.config import KiroCrewConfig

    _platform(monkeypatch, "darwin")
    _home_settings(monkeypatch, tmp_path / "home", '{"sandbox": false}')

    def broken(cls):
        raise ValueError("config unreadable")

    monkeypatch.setattr(KiroCrewConfig, "load", classmethod(broken))
    assert kiro_cli_confinement_carried_mode("off") == KIRO_CLI_CONFINEMENT_CARRIED_MODE


@pytest.mark.parametrize(
    ("agent", "carried"),
    [({"kas_bundle": True}, False), ({"kas_bundle": False}, True), ({}, True)],
    ids=["kas-bundle-true-kept", "kas-bundle-false-carried", "kas-bundle-unset-carried"],
)
def test_an_install_already_on_the_engine_keeps_its_tier(monkeypatch, tmp_path, agent, carried):
    """A saved ``agent.kas_bundle: true`` ran Crew's engine directly, never the relay,
    so there is no kiro-cli confinement to carry even with kiro-cli's switch on."""
    import json

    from kiro_crew.config.loader import KiroCrewConfig, config_path

    _platform(monkeypatch, "darwin")
    _home_settings(monkeypatch, tmp_path / "home", '{"sandbox": true}')
    path = config_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"agent": agent}), encoding="utf-8")
    KiroCrewConfig.load()
    mode = kiro_cli_confinement_carried_mode("off")
    assert mode == (KIRO_CLI_CONFINEMENT_CARRIED_MODE if carried else None)
    assert _launch_tier(mode, "off") == ("auto" if carried else "off")


def _switch_on(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, agent: dict | None = None) -> None:
    import json

    from kiro_crew.config.loader import KiroCrewConfig, config_path

    _platform(monkeypatch, "darwin")
    _home_settings(monkeypatch, tmp_path / "home", '{"sandbox": true}')
    if agent is not None:
        path = config_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({"agent": agent}), encoding="utf-8")
        KiroCrewConfig.load()


def _carried(environ: dict[str, str] | None = None, pin: str = "") -> bool:
    mode = kiro_cli_confinement_carried_mode("off", environ=environ or {}, pin=pin)
    return mode == KIRO_CLI_CONFINEMENT_CARRIED_MODE


def test_the_relay_route_carries_the_tier(monkeypatch, tmp_path) -> None:
    """With every relay-era rule answering the relay, the tier is carried."""
    _switch_on(monkeypatch, tmp_path)
    assert _carried()


@pytest.mark.parametrize(
    ("signed_in", "environ", "carried"),
    [(True, {}, False), (False, {}, True), (True, {"KIROCREW_KIRO_BIN": "/x/kiro"}, True)],
    ids=["preview-signed-in-kept", "preview-no-sign-in-carried", "preview-operator-bin-carried"],
)
def test_the_sharing_preview_rule(monkeypatch, tmp_path, signed_in, environ, carried) -> None:
    """Rule 2: the preview with a usable Crew sign-in ran the engine."""
    _switch_on(monkeypatch, tmp_path, {"kas_bundle": False})
    monkeypatch.setattr(kas_base_route, "_sharing_preview_on", lambda: True)
    monkeypatch.setattr(kas_base_route, "_crew_signed_in", lambda: signed_in)
    assert _carried(environ) is carried


@pytest.mark.parametrize(
    ("agent", "signed_in", "engine_ran", "carried"),
    [
        ({}, True, False, False),
        ({}, False, True, False),
        ({}, False, False, True),
        ({"kas_bundle": False}, True, True, True),
    ],
    ids=["unset-signed-in-kept", "unset-engine-ran-kept", "unset-neither-carried", "saved-false"],
)
def test_the_build_default_rule(monkeypatch, tmp_path, agent, signed_in, engine_ran, carried):
    """Rule 3: an undeclared ``agent.kas_bundle`` with a Crew sign-in or a prior
    engine start ran the engine; a saved value always wins."""
    _switch_on(monkeypatch, tmp_path, agent)
    monkeypatch.setattr(kas_base_route, "_crew_signed_in", lambda: signed_in)
    # The marker read is its own unit below; here only the rule's routing is judged.
    monkeypatch.setattr(kas_base_route, "_engine_has_run", lambda: engine_ran)
    assert _carried() is carried


_HAS_NOFOLLOW = hasattr(__import__("os"), "O_NOFOLLOW")


@pytest.mark.skipif(not _HAS_NOFOLLOW, reason="needs O_NOFOLLOW")
def test_a_real_engine_ran_marker_is_a_prior_start(monkeypatch, tmp_path) -> None:
    from kiro_crew.config.paths import data_home

    _switch_on(monkeypatch, tmp_path, {})
    marker = data_home() / "kas" / "engine-ran"
    marker.parent.mkdir(parents=True, exist_ok=True)
    marker.write_text("1\n", encoding="utf-8")
    assert kas_base_route._engine_has_run() is True
    assert not _carried()


def test_without_a_no_follow_open_the_marker_counts_as_not_run(monkeypatch, tmp_path) -> None:
    """A platform with no ``O_NOFOLLOW`` (Windows) cannot read the marker safely, so it
    is treated as not run, which keeps the carry."""
    import os

    from kiro_crew.config.paths import data_home

    _switch_on(monkeypatch, tmp_path, {})
    marker = data_home() / "kas" / "engine-ran"
    marker.parent.mkdir(parents=True, exist_ok=True)
    marker.write_text("1\n", encoding="utf-8")
    monkeypatch.delattr(os, "O_NOFOLLOW", raising=False)
    assert kas_base_route._engine_has_run() is False
    assert _carried()


@pytest.mark.skipif(not _HAS_NOFOLLOW, reason="needs O_NOFOLLOW")
@pytest.mark.parametrize("linked", ["directory", "marker"])
def test_a_linked_engine_ran_marker_is_not_a_prior_start(monkeypatch, tmp_path, linked) -> None:
    """A link at ``kas`` or at the marker was not made by the gateway: the tier is carried."""
    from kiro_crew.config.paths import data_home

    _switch_on(monkeypatch, tmp_path, {})
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    (elsewhere / "engine-ran").write_text("1\n", encoding="utf-8")
    kas_dir = data_home() / "kas"
    if linked == "directory":
        kas_dir.symlink_to(elsewhere, target_is_directory=True)
    else:
        kas_dir.mkdir(parents=True)
        (kas_dir / "engine-ran").symlink_to(elsewhere / "engine-ran")
    assert _carried()


@pytest.mark.parametrize(
    ("pin", "agent", "carried"),
    [
        ("kiro", {}, True),
        ("", {"acp_backend": "kiro"}, True),
        ("kas", {}, False),
    ],
    ids=["bot-pin-kiro-carried", "stored-kiro-carried", "bot-pin-kas-kept"],
)
def test_a_stored_kiro_cli_pick_keeps_the_relay(monkeypatch, tmp_path, pin, agent, carried):
    """Rule 4: a stored Kiro CLI pick ran the relay even where the build default and
    a missing kiro-cli would have chosen the engine."""
    _switch_on(monkeypatch, tmp_path, agent)
    monkeypatch.setattr(kas_base_route, "_crew_signed_in", lambda: True)
    monkeypatch.setattr(kas_base_route, "_kiro_bin", lambda _env, _home: (True, None))
    assert _carried(pin=pin) is carried


@pytest.mark.parametrize(
    ("kiro_bin", "signed_out", "vault", "environ", "carried"),
    [
        ((True, None), False, False, {}, False),
        ((False, None), False, False, {}, True),
        ((True, "/opt/kiro-cli"), True, False, {}, False),
        ((True, "/opt/kiro-cli"), True, True, {}, True),
        ((True, "/opt/kiro-cli"), True, False, {"KIROCREW_KIRO_BIN": "/opt/kiro-cli"}, True),
    ],
    ids=["absent-kept", "lookup-failed-carried", "signed-out-kept", "vault-carried", "operator"],
)
def test_a_relay_that_could_not_run(
    monkeypatch, tmp_path, kiro_bin, signed_out, vault, environ, carried
):
    """Rule 5: no kiro-cli found, or kiro-cli proven signed out, ran the engine; a
    failed lookup, the operator's own binary and a vault identity keep the relay."""
    _switch_on(monkeypatch, tmp_path, {"kas_bundle": False})
    monkeypatch.setattr(kas_base_route, "_kiro_bin", lambda _env, _home: kiro_bin)
    monkeypatch.setattr(kas_base_route, "_kiro_cli_signed_out", lambda _env, _home: signed_out)
    monkeypatch.setattr(kas_base_route, "_vault_holds_identity", lambda: vault)
    assert _carried(environ) is carried


@pytest.mark.parametrize(
    ("mode", "platform"),
    [
        # kiro-cli's switch confines only on macOS (``_kiro_cli_sandbox_owns_relay``).
        ("off", "linux"),
        ("off", "win32"),
        # Crew's own wrap is on already: the session's tier is kept, never loosened.
        ("auto", "darwin"),
        ("strict", "darwin"),
        (None, "darwin"),
    ],
)
def test_other_tiers_and_platforms_keep_their_tier(monkeypatch, tmp_path, mode, platform) -> None:
    _platform(monkeypatch, platform)
    _settings(monkeypatch, tmp_path, '{"sandbox": true}')
    assert kiro_cli_confinement_carried_mode(mode) is None


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("content", "expected"),
    [('{"sandbox": true}', "auto"), ('{"sandbox": TRUE}', "auto"), ('{"sandbox": false}', None)],
)
async def test_the_engine_plan_carries_the_tier(monkeypatch, tmp_path, content, expected):
    _platform(monkeypatch, "darwin")
    _settings(monkeypatch, tmp_path, content)
    ctx = SpawnContext(
        agent="kirocrew",
        work_dir=tmp_path,
        model=None,
        environ={},
        home=tmp_path,
        sandbox_mode="off",
    )
    harness = KasHarness()
    with patch.object(kas_bundle, "installed_bundle", return_value=_installed(tmp_path)):
        plan = await harness.resolve_spawn(ctx)
    assert plan.sandbox_mode == expected
    assert _launch_tier(plan.sandbox_mode, "off") == (expected or "off")
    # The SSH forward verdict reads the tier the engine is wrapped at.
    assert harness.spawn_sandbox_mode == (expected or "off")


@pytest.mark.parametrize(
    "module",
    ["kiro_crew.acp.runtime_spawn_launch", "kiro_crew.acp.client_start"],
)
def test_both_launch_drivers_wrap_at_the_plan_tier(module) -> None:
    """Each ``LaunchRequest`` takes the plan's tier before the session's."""
    import importlib

    tree = ast.parse(inspect.getsource(importlib.import_module(module)))
    requests = [
        node
        for node in ast.walk(tree)
        if isinstance(node, ast.Call)
        and getattr(node.func, "id", getattr(node.func, "attr", "")) == "LaunchRequest"
    ]
    assert requests, module
    for call in requests:
        mode = next(kw.value for kw in call.keywords if kw.arg == "sandbox_mode")
        assert ast.unparse(mode) == "plan.sandbox_mode or self._sandbox_mode", module
