"""The directory a ``kirocrew chat`` run works in.

A terminal chat's backend runs in the directory the command was started in, as
``kiro-cli chat`` does: the agent's commands run there, its relative paths resolve
against it, and the harness reads that directory's project agents and workspace
settings. So a file the person asks for "in this project" lands in that project,
and the command a permission prompt shows runs where the person typed
``kirocrew chat``. ``cli_chat_runs`` records the same resolved spelling for the
run, so ``--continue`` reopens a chat in the directory it worked in. ``--resume``
run from another directory works in that one: a recorded entry is agent-writable
data and never chooses where a chat runs.

The run's backend is the one the provider factory selects for its session key
(:func:`chat_backend`, the same selection call). Three starts fall back to the
shared terminal-chat workspace (``<workspace>/cli_chat``) and say so on stderr:

* a start directory that cannot be read any more (removed under the shell);
* on a backend that writes Kiro Crew's keys into the work dir's
  ``.kiro/settings/cli.json`` (``ACP_BACKENDS_TOOL_SEARCH_OVERLAY``,
  ``ACP_BACKENDS_EFFORT_OVERLAY``), one whose ``.kiro`` is a kiro home (the home
  directory, for one): there that file is the person's own kiro-cli defaults,
  which Kiro Crew never changes;
* on a backend whose every spawn is delegated to kiro-cli's internal sandbox
  (``ACP_BACKENDS_INTERNAL_SANDBOX``), one that sandbox must not be given
  (``sandbox_delegation``: the directory is, holds or sits inside a sealed target).
  The backend refuses such a workspace at start, so without the fallback a chat
  started there could not start at all.

A backend that delegates on some routes only (``ACP_BACKENDS_RELAY_INTERNAL_SANDBOX``)
picks its route at spawn, so it keeps the start directory and its own refusal at
start, as a dashboard session does.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path
from typing import TYPE_CHECKING

from kiro_crew.acp_backends import (
    ACP_BACKENDS_EFFORT_OVERLAY,
    ACP_BACKENDS_INTERNAL_SANDBOX,
    ACP_BACKENDS_TOOL_SEARCH_OVERLAY,
)
from kiro_crew.cli_chat_run_session import CLI_SESSION_KEY
from kiro_crew.config.loader import _session_work_dir
from kiro_crew.config.paths import kiro_home
from kiro_crew.sandbox_delegation import delegated_workspace_exposes_sealed_target
from kiro_crew.terminal_safe import safe_terminal_line

if TYPE_CHECKING:
    from kiro_crew.config import KiroCrewConfig


def chat_backend(cfg: KiroCrewConfig, session_key: str) -> str:
    """The backend the provider factory selects for *session_key*, before it is built.

    The factory's own selection call, with the arguments ``kirocrew chat`` gives it:
    no explicit backend and no required pick. Blocking (it reads config state).
    """
    # Imported here: members and the crewmate pins sit above config in the layering.
    from kiro_crew.crewmate_harness import crewmate_backend_pin
    from kiro_crew.members import select_provider_backend

    return select_provider_backend(
        session_key,
        cfg.agent.member_acp_backend,
        cfg.agent.acp_backend,
        crew_backend=crewmate_backend_pin(cfg, session_key),
        required_pick=None,
    )


def chat_work_dir(backend: str) -> Path:
    """The directory a run on *backend* works in. Blocking (it stats): run it off the loop."""
    try:
        start = Path.cwd().resolve()
    except OSError as exc:
        return _fall_back(f"The directory this chat was started in cannot be read ({exc}).")
    writes_overlay = (
        backend in ACP_BACKENDS_TOOL_SEARCH_OVERLAY or backend in ACP_BACKENDS_EFFORT_OVERLAY
    )
    if writes_overlay and _holds_kiro_home(start):
        return _fall_back(
            f"This chat does not work in {start}: its .kiro folder holds your own "
            "kiro-cli settings, which a chat working there would change."
        )
    if backend in ACP_BACKENDS_INTERNAL_SANDBOX:
        refusal = delegated_workspace_exposes_sealed_target(start)
        if refusal:
            return _fall_back(f"This chat cannot work in {start}: {refusal}")
    return start


def _holds_kiro_home(start: Path) -> bool:
    """Whether *start*'s ``.kiro`` is Kiro Crew's kiro home or the user's own ``~/.kiro``."""
    found = start / ".kiro"
    for home in (kiro_home(), Path(os.path.expanduser("~")) / ".kiro"):
        try:
            if os.path.samefile(found, home):
                return True
        except OSError:
            continue
    return False


def _fall_back(why: str) -> Path:
    shared = _session_work_dir(CLI_SESSION_KEY)
    print(safe_terminal_line(f"⚠  {why} It works in {shared} instead."), file=sys.stderr)
    return shared
