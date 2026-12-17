"""Would the relay-era route have run Crew's own engine for this KAS spawn?

Before every KAS spawn ran Crew's own engine, a route rule chose between the
kiro-cli relay and the engine (``kas_route.resolve_kas_route``, in this order):

1. a saved ``agent.kas_bundle: true`` chose the engine;
2. the ``chat_runtime_sharing`` preview with KAS's switch on chose it, given no
   ``KIROCREW_KIRO_BIN``, a route open to the switch and a usable Crew sign-in;
3. the build default chose it, given ``agent.kas_bundle`` undeclared, no
   ``KIROCREW_KIRO_BIN``, a route open to the switch, and a usable Crew sign-in
   or an engine that already ran here (the ``kas/engine-ran`` marker);
4. a route closed to the switch (a stored Kiro CLI pick, on the session's Bot
   pin or the installation) kept the relay;
5. a relay that could not run chose it: no kiro-cli found, or kiro-cli proven
   signed out while neither ``KIROCREW_KIRO_BIN`` named it nor Crew's vault held
   an identity.

An install the rule sent to the engine ran it directly at its own tier, never
inside kiro-cli's sandbox, so the carry-over in
:func:`kiro_crew.acp.harness.kas.kiro_cli_confinement_carried_mode` does not
apply to it. Each probe answers the way the old rule's own probe did on a
failure: it does not choose the engine, and the next rule decides.

Two parts of the old rule are process-local and start clear in every process
(the preview's and the first switch's cooldown after a failed engine start), so
a fresh process reads them as clear, as the old rule did. One part cannot be
replayed: whether a vault-backed relay spawn skipped kiro-cli's launcher
(``crew_entry_skips_launcher``) read kiro-cli's launcher, so a host whose vault
holds an identity is answered as the relay (the carry is kept). The build's
engine preference is always true here, because the caller spawns an installed
engine, and an installed engine answered it.
"""

from __future__ import annotations

import logging
from collections.abc import Mapping
from pathlib import Path

logger = logging.getLogger(__name__)

__all__ = ["base_route_ran_engine"]

#: The marker an engine start that succeeded here wrote, under the data home.
_ENGINE_RAN_PARTS = ("kas", "engine-ran")


def _saved_kas_bundle_true() -> bool:
    from kiro_crew.config.loader import KiroCrewConfig

    try:
        return KiroCrewConfig.load().agent.kas_bundle is True
    except Exception:  # noqa: BLE001 - an unreadable config keeps the later rules
        logger.debug("could not read agent.kas_bundle", exc_info=True)
        return False


def _sharing_preview_on() -> bool:
    from kiro_crew.acp.harness import kas as kas_harness

    return kas_harness._chat_sharing_preview_on()


def _kas_bundle_declared() -> bool | None:
    """Whether ``agent.kas_bundle`` is declared, or ``None`` when unreadable."""
    try:
        from kiro_crew.config.loader_document import _agent_key_declared

        return _agent_key_declared("kas_bundle")
    except Exception:  # noqa: BLE001 - an unreadable config keeps the later rules
        logger.debug("could not read agent.kas_bundle", exc_info=True)
        return None


def _stored_kiro_pick(pin: str) -> bool:
    from kiro_crew.acp_backends import STORED_BACKEND_KIRO

    if pin:
        return pin == STORED_BACKEND_KIRO
    try:
        from kiro_crew.config.loader_document import acp_backend_stored_as_kiro

        return acp_backend_stored_as_kiro()
    except Exception:  # noqa: BLE001 - an unreadable document is no Kiro CLI pick
        return False


def _crew_signed_in() -> bool:
    from kiro_crew.acp import kas_route

    try:
        return kas_route._crew_holds_usable_sign_in()
    except Exception:  # noqa: BLE001 - an unreadable vault proves no Crew sign-in
        return False


def _engine_has_run() -> bool:
    """The marker is a regular file in a real ``kas`` directory, reached with no link.

    The directory is opened with ``O_NOFOLLOW`` and the marker read relative to it
    without following, so no link at either name is traversed: a linked marker
    directory was not made by the gateway. Where the platform has no such open, the
    answer is False, which keeps the carry.
    """
    import os
    import stat

    from kiro_crew.config.paths import data_home

    nofollow = getattr(os, "O_NOFOLLOW", 0)
    directory = getattr(os, "O_DIRECTORY", 0)
    if not nofollow or not directory or os.stat not in os.supports_dir_fd:
        return False
    marker_dir = data_home().joinpath(*_ENGINE_RAN_PARTS[:-1])
    try:
        fd = os.open(marker_dir, os.O_RDONLY | nofollow | directory)
    except OSError:
        return False
    try:
        info = os.stat(_ENGINE_RAN_PARTS[-1], dir_fd=fd, follow_symlinks=False)
    except OSError:
        return False
    finally:
        os.close(fd)
    return stat.S_ISREG(info.st_mode)


def _kiro_bin(environ: Mapping[str, str], home: Path) -> tuple[bool, str | None]:
    """``(resolved, binary)``: a failed lookup is not an absent kiro-cli."""
    try:
        from kiro_crew.acp.client_spawn_env import _resolve_kiro_bin

        return True, _resolve_kiro_bin(environ=environ, home=home)
    except Exception:  # noqa: BLE001 - a failed check is not an absent install
        return False, None


def _vault_holds_identity() -> bool:
    try:
        from kiro_crew.auth.bridge import vault_holds_identity

        return vault_holds_identity()
    except Exception:  # noqa: BLE001 - the vault probe never decides on a failure
        return False


def _kiro_cli_signed_out(environ: Mapping[str, str], home: Path) -> bool:
    from kiro_crew.acp import kas_route

    return kas_route.kiro_cli_signed_out(environ=environ, home=home)


def _is_operator_override(binary: str, environ: Mapping[str, str]) -> bool:
    import os

    override = (environ.get("KIROCREW_KIRO_BIN") or "").strip()
    if not override:
        return False
    return os.path.normcase(os.path.abspath(binary)) == os.path.normcase(os.path.abspath(override))


def base_route_ran_engine(
    *, environ: Mapping[str, str], pin: str = "", home: Path | None = None
) -> bool:
    """True when the relay-era route rule would have chosen Crew's own engine.

    *pin* is the session's own Bot pin as stored (``SpawnContext.harness_pin``);
    ``""`` asks about the installation. Blocking (reads config, the vault and
    kiro-cli's sign-in); never raises.
    """
    home = Path.home() if home is None else home
    if _saved_kas_bundle_true():
        return True
    operator_bin = bool((environ.get("KIROCREW_KIRO_BIN") or "").strip())
    switch_open = not _stored_kiro_pick(pin)
    if not operator_bin and switch_open:
        if _sharing_preview_on() and _crew_signed_in():
            return True
        if _kas_bundle_declared() is False and (_crew_signed_in() or _engine_has_run()):
            return True
    if not switch_open:
        return False
    resolved, kiro_bin = _kiro_bin(environ, home)
    if not resolved:
        return False
    if not kiro_bin:
        return True
    if _is_operator_override(kiro_bin, environ) or _vault_holds_identity():
        return False
    return _kiro_cli_signed_out(environ, home)
