"""The Context-budget switch on a deploy skill survives a gateway restart.

``deploy._register_core_skills`` runs at every gateway start: it removes each
managed deploy-skill copy under ``<home>/skills`` and copies the packaged one
again. The switch is stored as ``inject_on_trigger: false`` in the installed
``SKILL.md`` (``SkillsLoader.set_inject_on_trigger``), and a packaged
``SKILL.md`` never carries it, so a plain recopy turned full-body injection
back on behind the user's back. The installer carries the opt-out onto the
fresh copy the same way the builtin sync does.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from kiro_crew import deploy
from kiro_crew import skills as skills_mod
from kiro_crew.frontmatter import SKILL_LOADER, parse_frontmatter


def _make_skill(root: Path, name: str, body: str, extra: str = "") -> Path:
    skill_dir = root / name
    skill_dir.mkdir(parents=True, exist_ok=True)
    (skill_dir / "SKILL.md").write_text(
        f"---\nname: {name}\ndescription: {body}\n{extra}---\n{body} body\n", encoding="utf-8"
    )
    return skill_dir


def _opted_out(dest_dir: Path) -> bool:
    meta = parse_frontmatter((dest_dir / "SKILL.md").read_text(encoding="utf-8"), SKILL_LOADER)
    return str(meta.get("inject_on_trigger", "")).strip().lower() == "false"


def _switch(home: Path, name: str, inject: bool) -> None:
    """Flip the switch through the real dashboard toggle, not a bare write."""
    loader = skills_mod.SkillsLoader(skills_path=home / "skills", install_builtins=False)
    assert loader.set_inject_on_trigger(name, inject) is True


@pytest.fixture()
def src(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    root = tmp_path / "deploy-src"
    _make_skill(root, "deploy-x", "v1")
    _make_skill(root, "deploy-y", "y1")
    monkeypatch.setattr(deploy, "_SKILLS_DIR", root)
    return root


@pytest.fixture()
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    home = tmp_path / "home"
    (home / "skills").mkdir(parents=True)
    monkeypatch.setattr(deploy, "config_dir", lambda: home)
    return home


def test_the_opt_out_survives_a_restart(src: Path, home: Path) -> None:
    deploy._register_core_skills()
    _switch(home, "deploy-x", False)
    assert _opted_out(home / "skills" / "deploy-x")

    deploy._register_core_skills()

    dest = home / "skills" / "deploy-x"
    assert _opted_out(dest)
    assert (dest / deploy._MANAGED_MARKER).is_file()
    # Only the skill the user switched off carries the line.
    assert not _opted_out(home / "skills" / "deploy-y")


def test_the_opt_out_rides_onto_an_updated_packaged_copy(src: Path, home: Path) -> None:
    deploy._register_core_skills()
    _switch(home, "deploy-x", False)

    _make_skill(src, "deploy-x", "v2")
    deploy._register_core_skills()

    dest = home / "skills" / "deploy-x"
    assert "v2 body" in (dest / "SKILL.md").read_text(encoding="utf-8")
    assert _opted_out(dest)


def test_switching_back_on_stays_on_after_a_restart(src: Path, home: Path) -> None:
    deploy._register_core_skills()
    _switch(home, "deploy-x", False)
    deploy._register_core_skills()
    _switch(home, "deploy-x", True)

    deploy._register_core_skills()

    dest = home / "skills" / "deploy-x"
    assert not _opted_out(dest)
    assert (dest / "SKILL.md").read_bytes() == (src / "deploy-x" / "SKILL.md").read_bytes()


def test_a_copy_left_on_is_the_packaged_file_verbatim(src: Path, home: Path) -> None:
    deploy._register_core_skills()
    deploy._register_core_skills()

    for name in ("deploy-x", "deploy-y"):
        installed = (home / "skills" / name / "SKILL.md").read_bytes()
        assert installed == (src / name / "SKILL.md").read_bytes()


def test_a_packaged_opt_out_is_installed_verbatim(src: Path, home: Path) -> None:
    _make_skill(src, "deploy-x", "v1", extra="inject_on_trigger: false\n")
    deploy._register_core_skills()
    deploy._register_core_skills()

    dest = home / "skills" / "deploy-x"
    assert _opted_out(dest)
    assert (dest / "SKILL.md").read_bytes() == (src / "deploy-x" / "SKILL.md").read_bytes()


def test_a_pass_limited_to_one_skill_carries_its_opt_out(src: Path, home: Path) -> None:
    deploy._register_core_skills()
    _switch(home, "deploy-x", False)

    deploy._register_core_skills(only="deploy-x")

    assert _opted_out(home / "skills" / "deploy-x")
