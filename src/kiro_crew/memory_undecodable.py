"""The global store's markdown memory files whose bytes are not valid UTF-8.

Every reader of the markdown memory skips such a file and goes on: the context
build leaves the preferences or projects section out, the activity index drops a
history day, and the index rebuild leaves the file unindexed. Each writes only a
log warning. This module answers which files those are, so the Memory page can
name them and say how to fix them (``/api/memory/stats``'s ``undecodable_files``
and ``undecodable_files_more``).

The folder is admitted the way the store admits it before it reads anything:
:meth:`kiro_crew.memory_files.LocalMemoryFiles._read_root_guard`. A folder that
gate refuses (a linked workspace, memory folder or history folder, an untrusted
UNC workspace) has no file the store reads, so none is named. The bytes are then
read the way the store's own guarded reader reads them:
:func:`kiro_crew.hooks.safe_read_file_bytes_nolink` confined to the memory
folder. A file that reader refuses (a link, a hardlink, a special file, one over
its size cap) is a different problem, which the reader already audits, and is not
named here. Only a file that reads and then fails a strict UTF-8 decode is.
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import NamedTuple

from kiro_crew.hooks import FileTooLargeError, safe_read_file_bytes_nolink
from kiro_crew.memory import HISTORY_DIR_NAME, PREFERENCES_FILE, PROJECTS_FILE, memory_dir

logger = logging.getLogger(__name__)

#: How many file names one answer carries. The history folder is agent-writable,
#: so the count of damaged day files has no bound of its own; the answer names the
#: first ones and counts the rest in ``more``.
MAX_UNDECODABLE_NAMES = 20


class UndecodableMemoryFiles(NamedTuple):
    """Which memory files are not valid UTF-8, named up to the cap and counted past it."""

    #: Names relative to the memory folder, at most :data:`MAX_UNDECODABLE_NAMES`.
    names: list[str]
    #: How many more files are not valid UTF-8 than ``names`` holds.
    more: int


def _root_admitted(root: Path) -> bool:
    """True when the store's own root gate admits a read under *root*.

    The default store's roots, built the way ``MemoryStore`` builds them. A store
    served by another file provider has no local files to probe, so it is not
    admitted; nor is one whose gate raises (memory still being restored).
    """
    from kiro_crew.memory_files import LocalMemoryFiles, memory_files_for
    from kiro_crew.platform.interfaces import MemoryRoots

    roots = MemoryRoots(workspace=root.parent, memory_dir=root, history_dir=root / HISTORY_DIR_NAME)
    try:
        files = memory_files_for(roots)
        return isinstance(files, LocalMemoryFiles) and files._read_root_guard()
    except Exception:  # noqa: BLE001 - a folder the store cannot read has nothing to name
        logger.debug("memory folder not admitted for the UTF-8 probe", exc_info=True)
        return False


def _undecodable(path: Path, root: Path) -> bool:
    """True when *path* reads through the guarded reader and is not UTF-8 text."""
    try:
        data = safe_read_file_bytes_nolink(str(path), within_root=str(root))
    except (FileTooLargeError, OSError):
        return False
    if data is None:
        return False
    try:
        data.decode("utf-8")
    except UnicodeDecodeError:
        return True
    return False


def undecodable_memory_files(root: Path | None = None) -> UndecodableMemoryFiles:
    """The files in the memory folder that are not valid UTF-8.

    *root* is the memory folder, the global store's by default. ``names`` lists
    ``preferences.md`` and ``projects.md`` first, then ``history/<day>.md`` in name
    order, with ``/`` as the separator on every platform, and holds at most
    :data:`MAX_UNDECODABLE_NAMES` names; ``more`` counts the ones past that. A
    missing folder or file is not damaged. A folder the store's root gate refuses
    answers nothing: the store reads no file under it.
    """
    root = memory_dir() if root is None else root
    if not _root_admitted(root) or not root.is_dir():
        return UndecodableMemoryFiles([], 0)
    found = [name for name in (PREFERENCES_FILE, PROJECTS_FILE) if _undecodable(root / name, root)]
    history = root / HISTORY_DIR_NAME
    more = 0
    if history.is_dir():
        for path in sorted(history.glob("*.md")):
            if not _undecodable(path, root):
                continue
            if len(found) < MAX_UNDECODABLE_NAMES:
                found.append(f"{HISTORY_DIR_NAME}/{path.name}")
            else:
                more += 1
    return UndecodableMemoryFiles(found, more)
