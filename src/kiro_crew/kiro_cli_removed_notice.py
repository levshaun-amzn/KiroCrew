"""The one-time dashboard notice that Kiro Crew runs without Kiro CLI.

This release runs every KAS chat on Kiro Crew's own bundled Kiro Agent engine and
drops the Kiro CLI harness, so an install that used Kiro CLI before the upgrade is
told so once, in a dialog the owner closes with "Got it". See the
the-kiro-cli-removal-is-announced-once-per-install entry in docs/decisions.

The install counts as a Kiro CLI user when any of these holds, all read-only:

* the saved ``agent.acp_backend`` or ``agent.member_acp_backend`` is
  :data:`~kiro_crew.agent_sdk.backends.STORED_BACKEND_KIRO`, read from the documents
  before a load maps it to KAS (``config.loader_document``);
* a Bot's saved harness pin (``agents.<name>.acp_backend``) is that value;
* first-run setup finished under an earlier release (its setup-complete marker is
  older than this module's installed file), kiro-cli's own identity store exists,
  and the engine-ran marker (``kas/engine-ran`` under the data home) is absent, so
  chats here ran on kiro-cli's relay. A fresh install never matches.

Dismissal is once per data home, like the KAS telemetry note
(``agent_sdk.kas_telemetry_notice``): an ``O_EXCL`` marker in the data home, so the
dialog does not come back in another browser. Nothing here rewrites a user file.
"""

from __future__ import annotations

import logging
import os
import sys
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

#: Created once per data home when the owner closes the dialog.
MARKER_FILENAME = "announced-kiro-cli-removed"

#: The marker an engine start that succeeded here wrote, under the data home.
_ENGINE_RAN_PARTS = ("kas", "engine-ran")


def _marker_path() -> Path:
    from kiro_crew.config.paths import config_dir

    return config_dir() / MARKER_FILENAME


def dismissed() -> bool:
    """Whether the owner already closed the dialog on this data home. Blocking (a stat)."""
    try:
        return os.path.lexists(_marker_path())
    except (OSError, ValueError):
        return False


def dismiss() -> bool:
    """Record that the dialog was closed. True once the marker exists. Blocking; never raises."""
    try:
        path = _marker_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except FileExistsError:
        return True
    except OSError:
        logger.warning("could not record the Kiro CLI removal notice as read", exc_info=True)
        return False
    os.close(fd)
    return True


def _saved_kiro_choice() -> bool:
    from kiro_crew.agent_sdk.backends import STORED_BACKEND_KIRO
    from kiro_crew.config.loader_document import _stored_agent_value

    return any(
        _stored_agent_value(key) == STORED_BACKEND_KIRO
        for key in ("acp_backend", "member_acp_backend")
    )


def _bot_pinned_to_kiro(config: Any) -> bool:
    from kiro_crew.agent_sdk.backends import STORED_BACKEND_KIRO
    from kiro_crew.crewmate_harness import crewmate_pin_for

    for crew in list(getattr(config, "agents", {}) or {}):
        pin = crewmate_pin_for(config, str(crew))
        if pin is not None and pin.stored == STORED_BACKEND_KIRO:
            return True
    return False


def _setup_finished_before_this_release(home: Path) -> bool:
    """First-run setup finished here before this release was installed. Two stats.

    The setup-complete marker (``kiro_prerequisite_service``) is written once, when
    first run finishes; this module's own file was laid down by the install of the
    release that removed Kiro CLI. A marker older than it was written by an earlier
    release, so this is an install that ran before the upgrade, never a fresh one.
    """
    from kiro_crew.kiro_prerequisite import _SETUP_COMPLETE_FILENAME

    marker = os.stat(home / _SETUP_COMPLETE_FILENAME)
    installed = os.stat(__file__)
    return marker.st_mtime < installed.st_mtime


def _relay_ran_here() -> bool:
    """Setup finished under an earlier release, on kiro-cli's relay. Four stats.

    kiro-cli's identity store exists, Crew's own engine never ran here, and first-run
    setup finished before this release (:func:`_setup_finished_before_this_release`),
    so a fresh install on a host that has kiro-cli does not count.
    """
    from kiro_crew.config.paths import data_home
    from kiro_crew.kiro_prerequisite import kiro_identity_store_path

    home = data_home()
    if home.joinpath(*_ENGINE_RAN_PARTS).exists():
        return False
    store = kiro_identity_store_path(sys.platform, Path.home(), dict(os.environ))
    if not store.exists():
        return False
    try:
        return _setup_finished_before_this_release(home)
    except OSError:
        return False


def was_kiro_cli_user(config: Any = None) -> bool:
    """Whether this install used Kiro CLI before the upgrade. Blocking; never raises."""
    try:
        if _saved_kiro_choice():
            return True
        if config is None:
            from kiro_crew.config.loader import KiroCrewConfig

            config = KiroCrewConfig.load()
        if _bot_pinned_to_kiro(config):
            return True
        return _relay_ran_here()
    except Exception:  # noqa: BLE001 - an informational notice never fails a read
        logger.debug("could not tell whether this install used Kiro CLI", exc_info=True)
        return False


def should_show() -> bool:
    """Whether the owner's dashboard shows the dialog now. Blocking; never raises."""
    return not dismissed() and was_kiro_cli_user()
