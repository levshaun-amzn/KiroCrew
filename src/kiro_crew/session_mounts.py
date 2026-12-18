"""A session's own folders and sandbox level: what an app's conversation runs in.

An app that makes a conversation through ``POST /v1/conversations`` may give it a
sandbox level (``crew.sandbox``, only ``strict``) and a set of folders
(``crew.mounts``, each ``read`` or ``read_write``, and ``crew.workdir``)
(``crew_api_conversations``). Every turn of that conversation binds them to the
session key it runs on (:func:`bind`) before its session exists, and the launch of
that session's agent process reads them back (:func:`launch_masks`):

* **The tier only goes up.** A bound session runs at :data:`TIER` or stricter: the
  provider factory raises the host's tier for it (:func:`raised_tier`), the governance
  floor still clamps it further up, and a launch that cannot apply the tier refuses
  the spawn (``acp.launch``). Nothing here can make a session looser than the host.
* **Mounts never reach past the grant.** Each mount sits strictly inside one of the
  workspace's roots, the folders the grant may show a session at all. Every root is
  hidden from the process and only the mounts are opened again, read-write or
  read-only, so a session of one project does not see the checkouts of another beside
  its own. A conversation with mounts always runs at :data:`TIER`.
* **Paths are taken as they are.** A mount or root is absolute, already normalised,
  an existing directory, and has no symbolic link anywhere in it
  (``realpath(path) == path``). No mount holds or sits inside another. The identity
  each mount had when its turn started (``st_dev``, ``st_ino``) goes to the sandbox,
  which refuses the spawn when the name reaches another directory by then
  (``sandbox_launcher_parts.mask_stages``).
* **One process each.** A bound session takes no pooled process and joins no shared
  chat runtime: both were spawned without its masks
  (``session_allocation_parts.cold_start_reads``, ``acp.chat_runtime_sharing``).
* **It starts no other work.** Work the gateway would start for the session on its
  own (a spawned agent, a new session, a workflow, a scheduled job) would run without
  these masks, so an internal request made as a bound session is refused
  (``dashboard.token_auth``), except the few that only report on the session itself
  (:data:`ALLOWED_INTERNAL_PATHS`).

The registry is memory only and lives in the gateway process: a restart forgets every
binding, and with it the turns that were running (a restart stops them).
"""

from __future__ import annotations

import os
import stat
import threading
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Final

#: The one tier a conversation may ask for, and the tier every conversation with
#: mounts runs at.
TIER: Final = "strict"
#: The two ways a mount can be opened.
READ: Final = "read"
READ_WRITE: Final = "read_write"
ACCESS: Final = (READ, READ_WRITE)

#: Internal routes a bound session may still call: none of them starts work.
ALLOWED_INTERNAL_PATHS: Final = frozenset({"/api/session-keepalive"})


class WorkspaceRefused(ValueError):
    """A workspace that is not allowed, with the contract error code that says why."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


@dataclass(frozen=True)
class Mount:
    """One folder a session sees: its canonical path and whether it may write there."""

    path: str
    writable: bool

    def served(self) -> dict[str, str]:
        return {"path": self.path, "access": READ_WRITE if self.writable else READ}


@dataclass(frozen=True)
class SessionWorkspace:
    """What one session runs in: the roots it hides, the mounts it opens again, its
    working directory, and the tier it runs at. ``mounts`` empty: the tier alone."""

    roots: tuple[str, ...] = ()
    mounts: tuple[Mount, ...] = ()
    workdir: str = ""
    tier: str = TIER


@dataclass(frozen=True)
class WorkspaceMasks:
    """What the launch adds for a bound session: folders to hide, folders to open
    again read-only and read-write, the identity each opened folder must have, and the
    tier its process must be wrapped at."""

    hidden: tuple[str, ...]
    readonly: tuple[str, ...]
    writable: tuple[str, ...]
    ids: tuple[tuple[str, int, int], ...]
    #: The tier the process must be wrapped at.
    tier: str = TIER


def _refuse(code: str, message: str) -> WorkspaceRefused:
    return WorkspaceRefused(code, message)


def _within(path: str, parent: str) -> bool:
    """Whether *path* is strictly below *parent*; both canonical."""
    return path.startswith(parent.rstrip(os.sep) + os.sep)


def _real_directory(path: object, what: str) -> str:
    """*path* when it is an absolute, normalised directory with no link in it.

    Blocking. Raises :class:`WorkspaceRefused` otherwise.
    """
    if not isinstance(path, str) or not path or "\x00" in path:
        raise _refuse("invalid_request", f"{what} must be a non-empty path")
    if not os.path.isabs(path) or os.path.normpath(path) != path:
        raise _refuse("invalid_request", f"{what} must be an absolute path written without . or ..")
    try:
        info = os.lstat(path)
        real = os.path.realpath(path)
    except (UnicodeError, ValueError):
        raise _refuse("invalid_request", f"{what} is not a path this host can name") from None
    except OSError:
        raise _refuse("mount_not_found", f"{what} is not an existing directory") from None
    if stat.S_ISLNK(info.st_mode) or real != path:
        raise _refuse("mount_is_link", f"{what} goes through a symbolic link")
    if not stat.S_ISDIR(info.st_mode):
        raise _refuse("mount_not_found", f"{what} is not an existing directory")
    return path


def checked_roots(roots: Iterable[str]) -> tuple[str, ...]:
    """*roots* as the folders a workspace may open mounts in. Blocking.

    A root that is not an existing real directory gives no mount at all, so it is
    refused here rather than dropped.
    """
    kept = tuple(dict.fromkeys(_real_directory(root, "a granted folder") for root in roots))
    return kept


def check_workspace(
    mounts: object,
    workdir: object,
    roots: Sequence[str],
    *,
    forbidden: Sequence[str] = (),
) -> SessionWorkspace:
    """The workspace a request asks for, or :class:`WorkspaceRefused`. Blocking.

    *mounts* is the request's ``crew.mounts`` list and *workdir* its ``crew.workdir``
    (``None`` for the default). *roots* are the folders the caller's grant may show a
    session; with none, any mount is ``workspace_not_granted``. *forbidden* are folders
    no mount may hold or sit inside: the sandbox's own masks and the caller's declared
    secrets, which a window would otherwise open or lose writes under.
    """
    if not isinstance(mounts, list) or not mounts:
        raise _refuse("invalid_request", "crew.mounts must be a non-empty list")
    if not roots:
        raise _refuse(
            "workspace_not_granted", "this app's grant gives no folder a conversation can mount"
        )
    canonical_roots = checked_roots(roots)
    picked: list[Mount] = []
    for index, entry in enumerate(mounts):
        where = f"crew.mounts[{index}]"
        if not isinstance(entry, dict) or set(entry) - {"path", "access"}:
            raise _refuse("invalid_request", f"{where} must be an object with path and access")
        access = entry.get("access", READ)
        if access not in ACCESS:
            raise _refuse("invalid_request", f"{where}.access must be read or read_write")
        path = _real_directory(entry.get("path"), f"{where}.path")
        if not any(_within(path, root) for root in canonical_roots):
            raise _refuse(
                "mount_outside_grant", f"{where}.path is not inside a folder this grant gives"
            )
        for other in picked:
            if path == other.path or _within(path, other.path) or _within(other.path, path):
                raise _refuse("invalid_request", f"{where}.path is or holds another mount")
        for mask in forbidden:
            if path == mask or _within(path, mask) or _within(mask, path):
                raise _refuse("mount_forbidden", f"{where}.path holds a folder the sandbox hides")
        picked.append(Mount(path, access == READ_WRITE))
    if workdir is None:
        chosen = next((m.path for m in picked if m.writable), picked[0].path)
    else:
        chosen = _real_directory(workdir, "crew.workdir")
        if not any(chosen == m.path or _within(chosen, m.path) for m in picked):
            raise _refuse("invalid_request", "crew.workdir must be a mount or inside one")
    return SessionWorkspace(roots=canonical_roots, mounts=tuple(picked), workdir=chosen)


def served(workspace: SessionWorkspace) -> dict[str, Any]:
    """The ``crew`` fields a conversation answers with for *workspace*."""
    out: dict[str, Any] = {"sandbox": workspace.tier}
    if workspace.mounts:
        out["mounts"] = [m.served() for m in workspace.mounts]
        out["workdir"] = workspace.workdir
    return out


def to_record(workspace: SessionWorkspace) -> dict[str, Any]:
    """*workspace* as a conversation record keeps it."""
    return {
        "tier": workspace.tier,
        "roots": list(workspace.roots),
        "mounts": [m.served() for m in workspace.mounts],
        "workdir": workspace.workdir,
    }


def from_record(raw: object) -> SessionWorkspace:
    """A kept workspace, or ``ValueError``: a record is never half believed."""
    if not isinstance(raw, Mapping) or set(raw) != {"tier", "roots", "mounts", "workdir"}:
        raise ValueError("workspace record has the wrong fields")
    roots, mounts, workdir = raw["roots"], raw["mounts"], raw["workdir"]
    if raw["tier"] != TIER or not isinstance(roots, list) or not isinstance(mounts, list):
        raise ValueError("workspace record has a wrong value")
    if not all(isinstance(r, str) and os.path.isabs(r) for r in roots):
        raise ValueError("workspace record has a wrong root")
    picked: list[Mount] = []
    for entry in mounts:
        if (
            not isinstance(entry, Mapping)
            or set(entry) != {"path", "access"}
            or not isinstance(entry["path"], str)
            or entry["access"] not in ACCESS
        ):
            raise ValueError("workspace record has a wrong mount")
        picked.append(Mount(entry["path"], entry["access"] == READ_WRITE))
    if not isinstance(workdir, str) or bool(picked) != bool(workdir) or bool(picked) != bool(roots):
        raise ValueError("workspace record has a wrong working directory")
    return SessionWorkspace(roots=tuple(roots), mounts=tuple(picked), workdir=workdir)


def recheck(
    workspace: SessionWorkspace, roots: Sequence[str], forbidden: Sequence[str] = ()
) -> None:
    """Refuse a kept *workspace* that its grant would not give now. Blocking.

    The roots must still be among *roots*, the folders the grant gives today, and each
    mount and the working directory must still pass :func:`check_workspace`.
    """
    if not workspace.mounts:
        return
    now = set(checked_roots(roots)) if roots else set()
    if not set(workspace.roots) <= now:
        raise _refuse(
            "workspace_not_granted", "this grant no longer gives the conversation's folders"
        )
    check_workspace(
        [m.served() for m in workspace.mounts],
        workspace.workdir,
        workspace.roots,
        forbidden=forbidden,
    )


# --- the registry ------------------------------------------------------------------

_LOCK = threading.Lock()
_BOUND: dict[str, SessionWorkspace] = {}


def bind(session_key: str, workspace: SessionWorkspace) -> None:
    """Run *session_key*'s session in *workspace*. A key already bound is refused."""
    if not session_key:
        raise ValueError("a workspace needs a session key")
    with _LOCK:
        if session_key in _BOUND:
            raise ValueError("this session already has a workspace")
        _BOUND[session_key] = workspace


def unbind(session_key: str) -> None:
    """Forget *session_key*'s workspace; a key with none is left as it is."""
    with _LOCK:
        _BOUND.pop(session_key, None)


def workspace_of(session_key: str | None) -> SessionWorkspace | None:
    """The workspace *session_key*'s session runs in, or ``None``."""
    if not session_key:
        return None
    with _LOCK:
        return _BOUND.get(session_key)


def confined(session_key: str | None) -> bool:
    """Whether *session_key*'s session runs in a workspace."""
    return workspace_of(session_key) is not None


def raised_tier(session_key: str | None, tier: str) -> str:
    """*tier*, raised to the workspace's for a bound *session_key*."""
    workspace = workspace_of(session_key)
    if workspace is None:
        return tier
    from kiro_crew.mcp_gateway.runtime_confinement import stricter_tier

    return stricter_tier(tier, workspace.tier)


def launch_masks(session_key: str | None) -> WorkspaceMasks | None:
    """What the launch of *session_key*'s process adds, or ``None`` when it is not bound.

    Blocking: each mount is read again here, so a folder that became a link or stopped
    being a directory since the turn started refuses the spawn
    (:class:`WorkspaceRefused`).
    """
    workspace = workspace_of(session_key)
    if workspace is None:
        return None
    readonly: list[str] = []
    writable: list[str] = []
    ids: list[tuple[str, int, int]] = []
    for mount in workspace.mounts:
        _real_directory(mount.path, "a mount")
        info = os.lstat(mount.path)
        ids.append((mount.path, info.st_dev, info.st_ino))
        (writable if mount.writable else readonly).append(mount.path)
    for root in workspace.roots:
        _real_directory(root, "a granted folder")
    # The gateway's internal-API secret, which a sandboxed process can otherwise read:
    # with it a shell could call the gateway as no session and start work outside
    # these folders. A bound session's own Kiro Crew tools are refused anyway.
    from kiro_crew.sandbox_tiers import app_backend_secret_mask_targets

    return WorkspaceMasks(
        hidden=tuple(dict.fromkeys((*workspace.roots, *app_backend_secret_mask_targets()))),
        readonly=tuple(readonly),
        writable=tuple(writable),
        ids=tuple(ids),
        tier=workspace.tier,
    )
