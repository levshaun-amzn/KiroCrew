"""Which markdown memory files are not valid UTF-8, for the Memory page to name.

Every test builds its own memory folder under ``tmp_path`` and passes it as the
root, so nothing reads the data home.
"""

from __future__ import annotations

import codecs
import os
from pathlib import Path

import pytest

from conftest import requires_symlinks
from kiro_crew.memory_files import LocalMemoryFiles
from kiro_crew.memory_startup import MemoryStartupUnavailable
from kiro_crew.memory_undecodable import (
    MAX_UNDECODABLE_NAMES,
    UndecodableMemoryFiles,
    undecodable_memory_files,
)

_BAD = b"# User Preferences\n\n- caf\xff\n"
_NONE = UndecodableMemoryFiles([], 0)


def _names(root: Path) -> list[str]:
    """The names, for a folder whose damaged files all fit under the cap."""
    found = undecodable_memory_files(root)
    assert found.more == 0, found
    return found.names


def _memory(tmp_path: Path) -> Path:
    root = tmp_path / "memory"
    (root / "history").mkdir(parents=True)
    return root


class TestUndecodableMemoryFiles:
    def test_a_missing_folder_names_nothing(self, tmp_path: Path) -> None:
        assert undecodable_memory_files(tmp_path / "absent") == _NONE

    def test_clean_files_name_nothing(self, tmp_path: Path) -> None:
        root = _memory(tmp_path)
        (root / "preferences.md").write_text("# User Preferences\n\n- café\n", encoding="utf-8")
        (root / "projects.md").write_text("# Active Projects\n", encoding="utf-8")
        (root / "history" / "2026-01-01.md").write_text("# 2026-01-01\n", encoding="utf-8")
        assert undecodable_memory_files(root) == _NONE

    def test_one_bad_byte_names_the_file(self, tmp_path: Path) -> None:
        root = _memory(tmp_path)
        (root / "preferences.md").write_bytes(_BAD)
        (root / "projects.md").write_text("# Active Projects\n", encoding="utf-8")
        assert _names(root) == ["preferences.md"]

    def test_a_utf8_byte_order_mark_is_utf8_text(self, tmp_path: Path) -> None:
        root = _memory(tmp_path)
        (root / "preferences.md").write_bytes(codecs.BOM_UTF8 + b"- zzqqx mode\r\n")
        assert undecodable_memory_files(root) == _NONE

    def test_a_utf16_save_is_named(self, tmp_path: Path) -> None:
        root = _memory(tmp_path)
        (root / "projects.md").write_bytes("- zzqqx project\r\n".encode("utf-16"))
        assert _names(root) == ["projects.md"]

    def test_documents_come_first_then_history_days_in_name_order(self, tmp_path: Path) -> None:
        root = _memory(tmp_path)
        (root / "history" / "2026-02-01.md").write_bytes(_BAD)
        (root / "history" / "2026-01-01.md").write_bytes(_BAD)
        (root / "history" / "2026-01-15.md").write_text("# 2026-01-15\n", encoding="utf-8")
        (root / "projects.md").write_bytes(_BAD)
        (root / "preferences.md").write_bytes(_BAD)
        assert _names(root) == [
            "preferences.md",
            "projects.md",
            "history/2026-01-01.md",
            "history/2026-02-01.md",
        ]

    def test_only_markdown_history_files_are_read(self, tmp_path: Path) -> None:
        root = _memory(tmp_path)
        (root / "history" / "notes.txt").write_bytes(_BAD)
        assert undecodable_memory_files(root) == _NONE

    def test_the_names_are_capped_and_the_rest_counted(self, tmp_path: Path) -> None:
        root = _memory(tmp_path)
        (root / "preferences.md").write_bytes(_BAD)
        for day in range(1, MAX_UNDECODABLE_NAMES + 5):
            (root / "history" / f"2026-01-{day:02d}.md").write_bytes(_BAD)
        (root / "history" / "2026-01-28.md").write_text("# 2026-01-28\n", encoding="utf-8")
        found = undecodable_memory_files(root)
        assert len(found.names) == MAX_UNDECODABLE_NAMES
        assert found.names[0] == "preferences.md"
        assert found.names[1] == "history/2026-01-01.md"
        assert found.names[-1] == f"history/2026-01-{MAX_UNDECODABLE_NAMES - 1:02d}.md"
        # 1 document and MAX + 4 days are damaged: MAX are named and 5 counted.
        assert found.more == 5

    def test_one_file_past_the_cap_is_counted(self, tmp_path: Path) -> None:
        root = _memory(tmp_path)
        for day in range(1, MAX_UNDECODABLE_NAMES + 2):
            (root / "history" / f"2026-01-{day:02d}.md").write_bytes(_BAD)
        found = undecodable_memory_files(root)
        assert len(found.names) == MAX_UNDECODABLE_NAMES
        assert found.more == 1

    @requires_symlinks
    def test_a_linked_file_is_not_read(self, tmp_path: Path) -> None:
        root = _memory(tmp_path)
        outside = tmp_path / "outside.md"
        outside.write_bytes(_BAD)
        os.symlink(outside, root / "preferences.md")
        assert undecodable_memory_files(root) == _NONE

    @requires_symlinks
    def test_a_linked_history_folder_is_not_read(self, tmp_path: Path) -> None:
        root = tmp_path / "memory"
        root.mkdir()
        elsewhere = tmp_path / "elsewhere"
        elsewhere.mkdir()
        (elsewhere / "2026-01-01.md").write_bytes(_BAD)
        os.symlink(elsewhere, root / "history", target_is_directory=True)
        assert undecodable_memory_files(root) == _NONE

    @requires_symlinks
    def test_a_linked_history_folder_hides_the_documents_too(self, tmp_path: Path) -> None:
        """The store's root gate refuses every read when ``history/`` is a link,
        ``projects.md`` included, so re-saving it would not bring it back."""
        root = tmp_path / "memory"
        root.mkdir()
        (root / "projects.md").write_bytes(_BAD)
        elsewhere = tmp_path / "elsewhere"
        elsewhere.mkdir()
        os.symlink(elsewhere, root / "history", target_is_directory=True)
        assert undecodable_memory_files(root) == _NONE

    @requires_symlinks
    def test_a_linked_memory_folder_is_not_read(self, tmp_path: Path) -> None:
        real = _memory(tmp_path)
        (real / "preferences.md").write_bytes(_BAD)
        linked = tmp_path / "linked-memory"
        os.symlink(real, linked, target_is_directory=True)
        assert undecodable_memory_files(linked) == _NONE

    def test_a_folder_the_root_gate_refuses_is_not_read(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        root = _memory(tmp_path)
        (root / "preferences.md").write_bytes(_BAD)
        monkeypatch.setattr(LocalMemoryFiles, "_read_root_guard", lambda self: False)
        assert undecodable_memory_files(root) == _NONE

    def test_a_root_gate_that_raises_names_nothing(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        def unavailable(self: LocalMemoryFiles) -> bool:
            raise MemoryStartupUnavailable("memory is being restored")

        root = _memory(tmp_path)
        (root / "preferences.md").write_bytes(_BAD)
        monkeypatch.setattr(LocalMemoryFiles, "_read_root_guard", unavailable)
        assert undecodable_memory_files(root) == _NONE
