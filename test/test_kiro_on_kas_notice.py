"""The one dashboard note that a stored Kiro CLI pick now runs on the KAS engine.

the a-kiro-cli-choice-runs-on-kas entry in docs/decisions: the user is told once,
after the KAS floor answers, and only when the pick really runs on KAS.
"""

from __future__ import annotations

import asyncio
from unittest.mock import MagicMock

import pytest

from kiro_crew import kiro_on_kas_notice as notice
from kiro_crew.agent_sdk import backend_install
from kiro_crew.agent_sdk import backends as registry
from kiro_crew.config import loader, loader_document

KAS = registry.ACP_BACKEND_KAS
KIRO = registry.ACP_BACKEND_KIRO


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setattr(loader, "config_dir", lambda: tmp_path)
    monkeypatch.setattr(registry, "_baseline", {KIRO, KAS})
    monkeypatch.setattr(registry, "_selectable", {KIRO, KAS})
    monkeypatch.setattr(registry, "_host_unservable", {})
    return tmp_path


def _stored(monkeypatch, value: bool, *, bundle: bool = False) -> None:
    """Store a real ``config.json`` that holds the Kiro CLI pick, or a KAS one."""
    import json
    import tempfile
    from pathlib import Path

    from kiro_crew.config.loader import _invalidate_config_cache

    agent = {"acp_backend": "kiro" if value else "kas", "kas_bundle": bundle}
    path = Path(tempfile.mkdtemp(dir=loader.config_dir())) / "config.json"
    path.write_text(json.dumps({"agent": agent}), encoding="utf-8")
    monkeypatch.setattr(loader, "config_path", lambda: path)
    monkeypatch.setattr(loader_document, "acp_backend_stored_as_kiro", lambda: value)
    _invalidate_config_cache()


def test_the_note_is_claimed_once(home, monkeypatch):
    _stored(monkeypatch, True)
    note = notice.prepare_note()
    assert note == {"title": notice.NOTE_TITLE, "body": notice.NOTE_BODY, "url": "/settings/agent"}
    assert (home / notice.MARKER_FILENAME).exists()
    assert notice.prepare_note() is None


def test_no_note_when_the_pick_is_not_kiro_cli(home, monkeypatch):
    _stored(monkeypatch, False)
    assert notice.prepare_note() is None
    assert not (home / notice.MARKER_FILENAME).exists()


def test_a_saved_kas_bundle_does_not_hold_back_the_note(home, monkeypatch):
    """``agent.kas_bundle`` is ignored, so a Kiro CLI pick moves onto KAS and is told."""
    _stored(monkeypatch, True, bundle=True)
    assert notice.prepare_note() is not None
    assert (home / notice.MARKER_FILENAME).exists()


def test_no_note_when_policy_denies_kas(home, monkeypatch):
    _stored(monkeypatch, True)
    registry.apply_selectable_denials({KAS})
    assert notice.prepare_note() is None


def test_delivery_waits_for_the_floor_then_notifies(home, monkeypatch):
    _stored(monkeypatch, True)
    state = MagicMock()

    async def _run():
        floor_done = asyncio.Event()

        async def _floor():
            await floor_done.wait()

        floor = asyncio.ensure_future(_floor())
        delivery = asyncio.ensure_future(notice.deliver_when_floor_lands(state, floor))
        await asyncio.sleep(0)
        assert not delivery.done()
        floor_done.set()
        return await asyncio.wait_for(delivery, timeout=30)

    assert asyncio.run(_run()) is True
    state.notify.assert_called_once()


def test_delivery_after_a_v3_verdict_sends_one_bell_note(home, monkeypatch):
    _stored(monkeypatch, True)
    state = MagicMock()

    async def _run():
        async def _floor():
            return None

        floor = asyncio.ensure_future(_floor())
        first = await asyncio.wait_for(notice.deliver_when_floor_lands(state, floor), timeout=30)
        second = await asyncio.wait_for(notice.deliver_when_floor_lands(state, floor), timeout=30)
        return first, second

    assert asyncio.run(_run()) == (True, False)
    state.notify.assert_called_once_with(
        notice.NOTE_KIND,
        notice.NOTE_TITLE,
        notice.NOTE_BODY,
        url=notice.NOTE_URL,
        channel=notice.NOTE_CHANNEL,
        i18n={"id": "kiro_cli_on_kas"},
    )
    # The English dashboard copy the note names must say what the note stores.
    import json
    from pathlib import Path

    catalog = Path(__file__).parent.parent / "website/src/i18n/locales/en.manual.json"
    copy = json.loads(catalog.read_text(encoding="utf-8"))["components"]["notifications"]
    assert copy["systemNote"]["kiro_cli_on_kas_title"] == notice.NOTE_TITLE
    assert copy["systemNote"]["kiro_cli_on_kas_body"] == notice.NOTE_BODY


def test_a_failed_wait_still_sends_the_note(home, monkeypatch):
    """The pick runs on KAS whatever the awaited task did, so the note still goes out."""
    _stored(monkeypatch, True)
    state = MagicMock()

    async def _run():
        async def _floor():
            raise RuntimeError("probe crashed")

        floor = asyncio.ensure_future(_floor())
        return await asyncio.wait_for(notice.deliver_when_floor_lands(state, floor), timeout=30)

    assert asyncio.run(_run()) is True
    state.notify.assert_called_once()


def test_the_panel_flag_reads_the_same_answer(home, monkeypatch):
    from kiro_crew.dashboard.handlers import acp_backend_status

    _stored(monkeypatch, True)
    assert acp_backend_status._kiro_selection_runs_on_kas() is True
    # KAS is the floor, so a host mark cannot take it away from the pick.
    registry.mark_backend_unservable(KAS, "too old")
    assert acp_backend_status._kiro_selection_runs_on_kas() is True


def test_a_kiro_cli_pick_would_run_on_kas_with_kas_saved(home, monkeypatch):
    """The Kiro CLI row's switch is dead even when the saved pick is KAS."""
    _stored(monkeypatch, False)
    assert notice.kiro_cli_runs_on_kas() is True
    assert notice.kiro_selection_runs_on_kas() is False


def test_a_saved_kas_bundle_does_not_keep_a_kiro_cli_choice_on_kiro_cli(home, monkeypatch):
    """``agent.kas_bundle`` is ignored, and no kiro-cli verdict is read."""
    _stored(monkeypatch, False, bundle=True)
    assert notice.kiro_cli_runs_on_kas() is True


@pytest.mark.parametrize(
    ("installed", "restart_required", "offered"),
    [
        (backend_install.INSTALLED, False, True),
        # A probe that could not decide does not block a spawn either.
        (backend_install.UNKNOWN, False, True),
        (backend_install.MISSING, False, False),
        (backend_install.INSTALLED, True, False),
    ],
)
def test_kas_is_offered_when_installed_with_no_restart_pending(
    home, monkeypatch, installed, restart_required, offered
):
    state = backend_install.BackendInstallState(
        KAS, "kas", installed, restart_required=restart_required
    )
    monkeypatch.setattr(backend_install, "probe_backend", lambda backend: {KAS: state}[backend])
    assert notice.kas_backend_offered() is offered


def test_kas_is_not_offered_when_policy_denies_it(home, monkeypatch):
    state = backend_install.BackendInstallState(KAS, "kas", backend_install.INSTALLED)
    monkeypatch.setattr(backend_install, "probe_backend", lambda backend: {KAS: state}[backend])
    registry.apply_selectable_denials({KAS})
    assert notice.kas_backend_offered() is False


def test_the_panel_row_flag_reads_the_same_answer(home, monkeypatch):
    """``GET /api/acp-backends`` carries the answer the Kiro CLI row reads."""
    import json

    from kiro_crew.dashboard.handlers import acp_backend_status as handler

    monkeypatch.setattr(handler, "_is_dashboard_owner", lambda _request: True)
    monkeypatch.setattr(handler, "_snapshot", lambda: [])
    monkeypatch.setattr(handler, "_crewmate_harness", lambda: None)

    def _body() -> dict:
        response = asyncio.run(handler.api_acp_backend_status(MagicMock()))
        return json.loads(response.text or "{}")

    _stored(monkeypatch, False)
    assert _body().get("kiro_cli_runs_on_kas") is True


def test_no_offer_when_the_overlay_owns_the_pick(home, monkeypatch):
    """The panel writes config.json; an overlay-owned pick would not change."""
    _stored(monkeypatch, True)
    monkeypatch.setattr(loader_document, "acp_backend_overlay_owned", lambda: True)
    assert notice.kiro_selection_runs_on_kas() is False
    assert notice.prepare_note() is None
    assert not (home / notice.MARKER_FILENAME).exists()


def test_the_overlay_check_reads_config_local(tmp_path, monkeypatch):
    import json

    local = tmp_path / "config.local.json"
    monkeypatch.setattr(loader, "config_local_path", lambda: local)
    assert loader_document.acp_backend_overlay_owned() is False
    local.write_text(json.dumps({"agent": {"streaming": False}}), encoding="utf-8")
    assert loader_document.acp_backend_overlay_owned() is False
    local.write_text(json.dumps({"agent": {"acp_backend": "kiro"}}), encoding="utf-8")
    assert loader_document.acp_backend_overlay_owned() is True


def test_schedule_logs_and_swallows_a_delivery_failure(monkeypatch, caplog):
    """A failed delivery must not reach the gateway: schedule() logs it and ends."""

    async def _boom(state, floor):
        raise RuntimeError("delivery crashed")

    monkeypatch.setattr(notice, "deliver_when_floor_lands", _boom)

    async def _run():
        task = notice.schedule(MagicMock(), None)
        await asyncio.wait_for(task, timeout=30)
        return task

    with caplog.at_level("WARNING", logger=notice.logger.name):
        task = asyncio.run(_run())
    assert task.exception() is None
    assert "Kiro CLI on KAS notice failed" in caplog.text
