"""Whether Task Runner may start a new run: the ``taskrunner.enabled`` switch.

The setting defaults off, so a new install shows no Task Runner until it is turned
on. An install upgraded from a build that shipped it on keeps it on: the config load
serves that state, and the gateway's start stores ``taskrunner.enabled`` once
(:func:`settle_task_runner_default`, ``config.migration.TASKRUNNER_DEFAULT_MARKER``),
with a leftover ``projects`` app record's state (the built-in app Task Runner was).
The dashboard's boot cleanup (:mod:`kiro_crew.apps.builtin_fold`) carries an off
record into the setting before it retires the record. Until then an off record is
read too, while no config file holds the setting: a gateway started without the
dashboard never runs that cleanup, and a cleanup whose write failed keeps the record,
so an off record still refuses the start until the setting is written. An on record
never turns it on: the record sits in a tree in-sandbox code can write.

The operator's ``apps`` governance allowlist decides it under the name ``projects``,
so a policy that does not list ``projects`` keeps Task Runner off whatever the local
setting says.

Only new starts read it: a run already going keeps going, and its page stays open.
"""

from __future__ import annotations

import json
import logging
import threading
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from kiro_crew.config.loader import KiroCrewConfig

#: The built-in app Task Runner was, and the name the ``apps`` allowlist knows it by.
TASK_RUNNER_FORMER_APP = "projects"

#: The answer every start path gives while the setting is off.
TASK_RUNNER_OFF_MESSAGE = (
    "Task Runner is turned off. Turn it on in Settings > Display > Sidebar to start tasks."
)


def task_runner_off() -> str | None:
    """Why a new Task Runner start is refused, or ``None`` when it may go ahead.

    Blocking (it reads the config files and the governance policy), so an async
    caller runs it in a worker thread.
    """
    # Call-time imports: the config loader and the activation gate are heavy, and
    # every caller already runs this off the event loop.
    from kiro_crew.apps.manager import _app_activation_denied, _read_installed
    from kiro_crew.config.loader import KiroCrewConfig

    on = KiroCrewConfig.load().taskrunner.enabled
    # The old record speaks only while no config file holds the setting itself, the
    # rule the carry follows too: a written key is a choice and wins. And only the
    # built-in's own record: an app a user installed under the same name is not it.
    # It only ever turns Task Runner off: the record sits in a tree in-sandbox code can
    # write, so it must not be a way to turn on what the setting leaves off.
    if not _switch_written():
        record = _read_installed(TASK_RUNNER_FORMER_APP)
        if record is not None and record.origin == "builtin" and not record.enabled:
            on = False
    if not on:
        return TASK_RUNNER_OFF_MESSAGE
    denied = _app_activation_denied(TASK_RUNNER_FORMER_APP)
    return f"Task Runner is turned off by policy: {denied}" if denied else None


def _switch_written() -> bool:
    """Whether ``config.json`` or ``config.local.json`` holds ``taskrunner.enabled`` itself.

    Read as the load reads them (:func:`read_endorsed_config_text`), so a key the
    gateway has not endorsed yet counts no more here than in the loaded setting.
    """
    from kiro_crew.config.loader import (
        config_local_path,
        config_path,
        read_endorsed_config_text,
    )

    for path in (config_path(), config_local_path()):
        try:
            data = json.loads(read_endorsed_config_text(path))
        except (OSError, ValueError):
            continue
        section = data.get("taskrunner") if isinstance(data, dict) else None
        if isinstance(section, dict) and "enabled" in section:
            return True
    return False


def settle_task_runner_default(upgraded: bool | None = None) -> bool:
    """Store the Task Runner switch once, when ``config.json`` has none; True if it wrote.

    Whether an earlier build used this home is read from the markers beside the file
    (``config.migration.TASKRUNNER_DEFAULT_MARKER``). This writes the answer into
    ``config.json``: the state an upgraded install had, else ``false``. *upgraded* is
    that decision as the gateway's own load made it (``cfg._taskrunner_upgraded``), so
    a marker changed after that load changes nothing; ``None`` reads the markers. A
    load that degraded a section leaves no decision, so the start writes nothing and a
    later start settles it. A file that already holds a bool costs one read and no lock; a
    lock another writer holds is not waited on. Only the gateway runs this
    (:func:`settle_in_background`), so a CLI command never rewrites ``config.json``.
    """
    from kiro_crew.config import migration
    from kiro_crew.config.loader import (
        config_dir,
        config_path,
        read_endorsed_config_text,
        update_config_locked,
    )

    path = config_path()
    if upgraded is None:
        upgraded = migration.taskrunner_upgrade_decision(config_dir())
    if not path.is_file():
        return False
    try:
        current = json.loads(read_endorsed_config_text(path))
    except (OSError, ValueError):
        return False
    if not isinstance(current, dict) or not migration.taskrunner_keep_on_due(current):
        return False
    wrote = False

    def _mutate(data: dict) -> dict | None:
        if not data:
            return None
        state = migration.taskrunner_settled_state(data, upgraded=upgraded)
        if state is None:
            return None
        section = data.get("taskrunner")
        if section is None:
            section = data["taskrunner"] = {}
        elif not isinstance(section, dict):
            return None  # a malformed section is the owner's to fix, never replaced
        section["enabled"] = state
        nonlocal wrote
        wrote = True
        return data

    try:
        update_config_locked(mutate=_mutate, wait_for_lock=False)
    except OSError:
        return False  # contended: a later start settles it
    return wrote


def settle_in_background(cfg: "KiroCrewConfig") -> threading.Thread | None:
    """Run :func:`settle_task_runner_default` beside the gateway's start, never in front of it.

    Uses the decision *cfg*'s load made, and the served config already holds the state
    it settles (the load serves an upgraded home's kept state in memory). A failure is
    logged and left for the next start.
    """
    upgraded = getattr(cfg, "_taskrunner_upgraded", None)
    if upgraded is None:
        return None

    def _run() -> None:
        try:
            settle_task_runner_default(upgraded)
        except Exception:  # noqa: BLE001 - best-effort; the next start tries again
            logging.getLogger(__name__).warning(
                "Could not store the Task Runner switch", exc_info=True
            )

    thread = threading.Thread(target=_run, name="kirocrew-taskrunner-settle", daemon=True)
    thread.start()
    return thread
