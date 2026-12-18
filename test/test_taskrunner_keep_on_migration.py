"""``taskrunner.enabled``: a new install starts with Task Runner off, an upgraded one keeps it.

The setting defaults off. A home an earlier build used (its ``connections_ui`` marker
exists on the first load that finds no Task Runner marker) showed Task Runner, so a
load serves the state the install had: the ``projects`` record's while the install
still holds it, else ``true``. A load writes only the sidecar; the gateway's start
stores the answer in ``config.json`` (``settle_task_runner_default``). A stored
``true`` or ``false`` is left alone, and a home this build sees first reads the default.
"""

from __future__ import annotations

import json
from typing import Any

import pytest

from kiro_crew.apps.manager import INSTALLED_META_FILENAME, app_dir
from kiro_crew.config.loader import KiroCrewConfig, config_local_path, config_path
from kiro_crew.config.migration import (
    CONNECTIONS_UI_MIGRATION_MARKER,
    TASKRUNNER_DEFAULT_MARKER,
    taskrunner_keep_on_due,
)
from kiro_crew.taskrunner_switch import (
    TASK_RUNNER_OFF_MESSAGE,
    settle_in_background,
    settle_task_runner_default,
    task_runner_off,
)

# Stamps do not decide anything: an earlier 0.18.0 pre-release used homes too.
OLD = {"meta": {"lastTouchedVersion": "0.18.0-nightly.20261217"}, "agent": {"provider": "acp"}}


def _write(data: dict, local: dict | None = None, *, earlier_build: bool = True) -> None:
    """Write config.json; *earlier_build* leaves the sidecar a 0.7+ build's load writes."""
    path = config_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    if earlier_build:
        (path.parent / CONNECTIONS_UI_MIGRATION_MARKER).write_text("{}", encoding="utf-8")
    path.write_text(json.dumps(data), encoding="utf-8")
    if local is not None:
        config_local_path().write_text(json.dumps(local), encoding="utf-8")


def _raw() -> str:
    return config_path().read_text(encoding="utf-8")


def _stored() -> dict[str, Any]:
    return json.loads(_raw()).get("taskrunner", {})


def _marker():
    """The sidecar a snapshot restore writes."""
    return config_path().parent / TASKRUNNER_DEFAULT_MARKER


def _connections_marker():
    return config_path().parent / CONNECTIONS_UI_MIGRATION_MARKER


def _gateway_start() -> KiroCrewConfig:
    """What the gateway's start does: load, store the switch beside it; then a later load."""
    cfg = KiroCrewConfig.load()
    thread = settle_in_background(cfg)
    if thread is not None:
        thread.join(timeout=30)
    return KiroCrewConfig.load()


def _seed_record(*, enabled: bool) -> None:
    root = app_dir("projects")
    root.mkdir(parents=True)
    record = {"name": "projects", "enabled": enabled, "origin": "builtin", "source": "builtin"}
    (root / INSTALLED_META_FILENAME).write_text(json.dumps(record), encoding="utf-8")


def test_a_new_install_starts_with_task_runner_off() -> None:
    # The gateway's first start writes the whole default document.
    KiroCrewConfig().save()
    assert _stored()["enabled"] is False
    assert _gateway_start().taskrunner.enabled is False
    assert task_runner_off() == TASK_RUNNER_OFF_MESSAGE


@pytest.mark.parametrize("data", [{"tunnel": {"enabled": False}}, {"timezone": "UTC"}])
def test_a_first_file_another_writer_made_reads_the_default(data: dict) -> None:
    # A blank pod, an eval run or ``kirocrew config set`` writes one section only.
    _write(data, earlier_build=False)
    assert KiroCrewConfig.load().taskrunner.enabled is False
    assert task_runner_off() == TASK_RUNNER_OFF_MESSAGE
    marker = json.loads(_connections_marker().read_text(encoding="utf-8"))
    assert marker["taskrunner_upgraded"] is False
    assert KiroCrewConfig.load().taskrunner.enabled is False


def test_a_load_never_rewrites_config_json_for_it() -> None:
    # A CLI command loads the config; only the gateway's start stores the switch.
    for earlier_build in (False, True):
        _write({"timezone": "UTC"}, earlier_build=earlier_build)
        if _marker().exists():
            _marker().unlink()
        KiroCrewConfig.load()
        assert "taskrunner" not in json.loads(_raw())


def test_the_gateway_start_stores_the_default_so_a_rewritten_marker_changes_nothing() -> None:
    _write({"tunnel": {"enabled": False}}, earlier_build=False)
    assert _gateway_start().taskrunner.enabled is False
    assert _stored() == {"enabled": False}
    # In-sandbox code can rewrite the markers; the answer is in config.json now.
    _connections_marker().write_text("{}", encoding="utf-8")
    assert _gateway_start().taskrunner.enabled is False
    assert task_runner_off() == TASK_RUNNER_OFF_MESSAGE
    assert _stored() == {"enabled": False}


def test_a_start_whose_load_left_no_decision_writes_nothing() -> None:
    # A load that degraded a section leaves no decision; a later start settles it,
    # so an upgrade is not turned off for good.
    _write(OLD)
    cfg = KiroCrewConfig.load()
    cfg._taskrunner_upgraded = None
    assert settle_in_background(cfg) is None
    assert "taskrunner" not in json.loads(_raw())
    assert KiroCrewConfig.load().taskrunner.enabled is True


def test_a_stored_bool_needs_no_lock(monkeypatch: pytest.MonkeyPatch) -> None:
    _write({**OLD, "taskrunner": {"enabled": True}})
    KiroCrewConfig.load()

    def locked(**_kwargs: Any) -> dict:
        raise AssertionError("took the config lock with nothing to settle")

    monkeypatch.setattr("kiro_crew.config.loader.update_config_locked", locked)
    settle_task_runner_default()


def test_a_contended_lock_is_not_waited_on(monkeypatch: pytest.MonkeyPatch) -> None:
    _write(OLD)
    KiroCrewConfig.load()
    seen: list[bool] = []

    def contended(**kwargs: Any) -> dict:
        seen.append(kwargs.get("wait_for_lock", True))
        raise OSError("held")

    monkeypatch.setattr("kiro_crew.config.loader.update_config_locked", contended)
    settle_task_runner_default()
    assert seen == [False]


def test_an_upgraded_install_without_the_key_keeps_task_runner_on() -> None:
    _write(OLD)
    assert KiroCrewConfig.load().taskrunner.enabled is True
    assert task_runner_off() is None
    assert _gateway_start().taskrunner.enabled is True
    assert _stored() == {"enabled": True}


@pytest.mark.parametrize("enabled", [False, True])
def test_an_upgraded_install_with_the_old_record_keeps_the_records_state(enabled: bool) -> None:
    _seed_record(enabled=enabled)
    _write(OLD)
    assert _gateway_start().taskrunner.enabled is enabled
    assert _stored() == {"enabled": enabled}


def test_a_later_choice_is_kept() -> None:
    _write(OLD)
    _gateway_start()
    data = json.loads(_raw())
    data["taskrunner"]["enabled"] = False
    config_path().write_text(json.dumps(data), encoding="utf-8")
    assert _gateway_start().taskrunner.enabled is False
    assert _stored() == {"enabled": False}


@pytest.mark.parametrize("value", [False, True])
def test_a_stored_value_is_kept(value: bool) -> None:
    _write({**OLD, "taskrunner": {"enabled": value}})
    assert _gateway_start().taskrunner.enabled is value
    assert _stored() == {"enabled": value}


def test_the_overlay_naming_the_key_wins_and_the_base_still_keeps_the_old_state() -> None:
    # The overlay can be removed later; the base must then hold what the install had.
    _write(OLD, local={"taskrunner": {"enabled": False}})
    assert _gateway_start().taskrunner.enabled is False
    assert _stored() == {"enabled": True}
    config_local_path().unlink()
    assert KiroCrewConfig.load().taskrunner.enabled is True


@pytest.mark.parametrize("value", [None, "false", 0])
def test_a_stored_value_that_is_not_a_bool_reads_as_the_old_on(value: object) -> None:
    # Earlier builds read anything but a literal false as on.
    _write({**OLD, "taskrunner": {"enabled": value}})
    assert _gateway_start().taskrunner.enabled is True
    assert _stored() == {"enabled": True}


def test_the_due_rule_reads_the_document_only() -> None:
    for data in ({}, OLD, {"taskrunner": {}}, {"taskrunner": {"enabled": None}}):
        assert taskrunner_keep_on_due(data) is True
    for value in (False, True):
        assert taskrunner_keep_on_due({"taskrunner": {"enabled": value}}) is False


def test_the_start_uses_its_own_loads_decision_not_a_later_sidecar() -> None:
    # The decision travels with the gateway's load, so a sidecar removed or rewritten
    # after that load cannot change what the start stores.
    _write({"tunnel": {"enabled": False}}, earlier_build=False)
    cfg = KiroCrewConfig.load()
    assert cfg._taskrunner_upgraded is False
    _marker().write_text(json.dumps({"upgraded": True}), encoding="utf-8")
    thread = settle_in_background(cfg)
    assert thread is not None
    thread.join(timeout=30)
    assert _stored() == {"enabled": False}


def test_a_malformed_section_is_never_replaced_at_the_start() -> None:
    _write({**OLD, "taskrunner": ["not", "a", "section"]})
    KiroCrewConfig.load()
    settle_task_runner_default()
    assert json.loads(_raw())["taskrunner"] == ["not", "a", "section"]


def test_an_oversized_or_non_file_marker_is_not_read() -> None:
    from kiro_crew.config.migration import taskrunner_upgrade_decision

    _write({"timezone": "UTC"}, earlier_build=False)
    _marker().write_text(json.dumps({"upgraded": True, "pad": "x" * 5000}), encoding="utf-8")
    assert taskrunner_upgrade_decision(_marker().parent) is False
    _marker().unlink()
    _marker().mkdir()
    assert taskrunner_upgrade_decision(_marker().parent) is False


def test_a_load_writes_no_sidecar_of_its_own() -> None:
    # The only record a load leaves is the field in the connections marker it
    # already writes; nothing new runs before the gateway binds.
    for earlier_build in (False, True):
        _write({"timezone": "UTC"}, earlier_build=earlier_build)
        KiroCrewConfig.load()
        assert not _marker().exists()


def test_a_null_in_the_overlay_is_unset_so_the_base_value_shows_through() -> None:
    _write({**OLD, "taskrunner": {"enabled": True}}, local={"taskrunner": {"enabled": None}})
    assert KiroCrewConfig.load().taskrunner.enabled is True
    _write({**OLD, "taskrunner": {"enabled": False}}, local={"taskrunner": {"enabled": None}})
    assert KiroCrewConfig.load().taskrunner.enabled is False


@pytest.mark.parametrize("marker", [None, {"taskrunner_upgraded": False}])
def test_a_restored_config_keeps_the_state_its_install_had(marker: dict | None) -> None:
    # A pre-change snapshot restored into a home that is new, with or without the
    # connections marker its own first load wrote.
    from kiro_crew.config.migration import mark_restored_config

    _write(OLD, earlier_build=False)
    if marker is not None:
        _connections_marker().write_text(json.dumps(marker), encoding="utf-8")
    assert KiroCrewConfig.load().taskrunner.enabled is False
    mark_restored_config(config_path().parent)
    assert _gateway_start().taskrunner.enabled is True
    assert _stored() == {"enabled": True}


def test_a_restored_config_that_holds_the_switch_needs_no_sidecar() -> None:
    from kiro_crew.config.migration import mark_restored_config

    _write({**OLD, "taskrunner": {"enabled": False}}, earlier_build=False)
    mark_restored_config(config_path().parent)
    assert not _marker().exists()


def test_a_snapshot_restore_marks_the_config_it_installs(tmp_path, monkeypatch) -> None:
    import io
    import tarfile

    from snapshot_helpers import unpinnable_argv

    from kiro_crew.snapshot import restore_main

    root = "kirocrew-snapshot-20260101T000000Z"
    members = {
        "MANIFEST.json": json.dumps(
            {"version": 4, "purpose": "backup", "components": {"config": "unresolved"}}
        ),
        "config.json": json.dumps(OLD),
    }
    bundle = tmp_path / "bundle.tar.gz"
    with tarfile.open(str(bundle), "w:gz") as tar:
        d = tarfile.TarInfo(root)
        d.type, d.mode = tarfile.DIRTYPE, 0o700
        tar.addfile(d)
        for name, text in members.items():
            data = text.encode("utf-8")
            info = tarfile.TarInfo(f"{root}/{name}")
            info.size, info.mode = len(data), 0o600
            tar.addfile(info, io.BytesIO(data))
    home = tmp_path / "home"
    home.mkdir()
    (home / CONNECTIONS_UI_MIGRATION_MARKER).write_text(
        json.dumps({"taskrunner_upgraded": False}), encoding="utf-8"
    )
    monkeypatch.setenv("KIROCREW_HOME", str(home))
    argv = [str(bundle), "--force", "--mode", "replace", "--components", "config"]
    assert restore_main(argv + unpinnable_argv()) == 0
    marker = json.loads((home / TASKRUNNER_DEFAULT_MARKER).read_text(encoding="utf-8"))
    assert marker == {"upgraded": True}


def test_a_load_never_opens_the_old_record_and_a_disabled_one_still_refuses(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # The gateway's load runs before the socket binds: the record is read later, by
    # the start's settle thread and by each start's own check.
    from kiro_crew.apps import manager

    _seed_record(enabled=False)
    _write(OLD)
    real, reads = manager._read_installed, []

    def _counted(*a: object, **kw: object):
        reads.append(a)
        return real(*a, **kw)

    monkeypatch.setattr(manager, "_read_installed", _counted)
    assert KiroCrewConfig.load().taskrunner.enabled is True
    assert reads == []
    assert task_runner_off() == TASK_RUNNER_OFF_MESSAGE
