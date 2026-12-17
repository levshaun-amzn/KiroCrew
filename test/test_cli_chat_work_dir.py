"""``kirocrew chat`` works in the directory it was started in.

The backend's cwd is the start directory, so a file the agent writes "in this
project" lands in that project, and the REPL names that directory under the banner.
A start directory that cannot be read falls back to the shared terminal-chat
workspace and says so. So, on a backend that writes the workspace ``cli.json``
overlay, does one whose ``.kiro`` is a kiro home, and on a backend whose every spawn
is delegated to kiro-cli's internal sandbox, one that sandbox would refuse.
"""

import sys
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from kiro_crew import cli_chat, cli_chat_work_dir
from kiro_crew.acp_backends import ACP_BACKEND_KAS, ACP_BACKEND_KIRO
from kiro_crew.cli_chat_run_session import CLI_SESSION_KEY
from kiro_crew.config import KiroCrewConfig
from kiro_crew.config.loader import _session_work_dir
from kiro_crew.testing.links import make_dir_link

#: ``_chat`` builds a ``SkillsLoader``, whose index and catalog worker outlive the test.
pytestmark = pytest.mark.usefixtures("close_skills_loaders")


@pytest.fixture
def project(monkeypatch, tmp_path):
    """Isolated homes and workspace, and a project directory the chat starts in.

    The OS home and the kiro home point into the test's tree too: the checks read
    ``~/.kiro`` and kiro-cli's sandbox switch from there.
    """
    monkeypatch.setenv("KIROCREW_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("KIROCREW_WORKSPACE", str(tmp_path / "workspace"))
    user_home = tmp_path / "user"
    user_home.mkdir()
    monkeypatch.setenv("HOME", str(user_home))
    monkeypatch.setenv("USERPROFILE", str(user_home))
    monkeypatch.setenv("KIRO_HOME", str(user_home / ".kiro"))
    path = tmp_path / "project"
    path.mkdir()
    monkeypatch.chdir(path)
    return path


@pytest.fixture
def chat(monkeypatch, project):
    """``_chat`` with a stubbed backend and turn.

    ``chat.built`` holds the provider's kwargs and ``chat.cfg`` the config it loads.
    """
    cfg = KiroCrewConfig()
    monkeypatch.setattr(cli_chat.KiroCrewConfig, "load", classmethod(lambda cls: cfg))
    monkeypatch.setattr(cli_chat, "_build_tool_gate", lambda agent, kiro_agent="": MagicMock())
    monkeypatch.setattr(cli_chat, "_send_and_print", AsyncMock())
    monkeypatch.setattr("kiro_crew.agent_sdk.backends.ensure_kiro_cli_kas_verdict", lambda: None)
    built: list[dict] = []
    provider = SimpleNamespace(
        start=AsyncMock(),
        shutdown=AsyncMock(),
        session_id="",
        context_usage_pct=lambda: 0.0,
    )

    def factory(_cfg):
        def build(_session_key, **kwargs):
            built.append(kwargs)
            return provider

        return build

    monkeypatch.setattr(cli_chat, "build_provider_factory", factory)
    return SimpleNamespace(built=built, cfg=cfg)


def _shared() -> str:
    return str(_session_work_dir(CLI_SESSION_KEY))


def _home_kiro_is(monkeypatch, project) -> None:
    """Make *project*'s own ``.kiro`` the kiro home, as the home directory's is."""
    (project / ".kiro").mkdir()
    monkeypatch.setenv("KIRO_HOME", str(project / ".kiro"))


@pytest.mark.asyncio
async def test_an_interactive_chat_works_in_its_start_directory_and_names_it(
    monkeypatch, chat, project, capsys
):
    def _eof(_prompt=""):
        raise EOFError

    monkeypatch.setattr("builtins.input", _eof)
    await cli_chat._chat(None, None)

    assert [kwargs["cwd"] for kwargs in chat.built] == [str(project.resolve())]
    assert f"Working in {project.resolve()}" in capsys.readouterr().out


@pytest.mark.asyncio
async def test_a_single_message_works_there_and_keeps_stdout_for_the_reply(chat, project, capsys):
    await cli_chat._chat("write long.txt in this project", None)

    assert [kwargs["cwd"] for kwargs in chat.built] == [str(project.resolve())]
    out = capsys.readouterr()
    assert "Working in" not in out.out
    assert out.err == ""


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("backend", "falls_back"), [(ACP_BACKEND_KIRO, True), (ACP_BACKEND_KAS, False)]
)
async def test_the_fallbacks_follow_the_backend_the_factory_selects(
    monkeypatch, chat, project, capsys, backend, falls_back
):
    """Only a backend that writes the overlay leaves a kiro home's directory."""
    _home_kiro_is(monkeypatch, project)
    chat.cfg.agent.acp_backend = backend

    await cli_chat._chat("hi", None)

    expected = _shared() if falls_back else str(project.resolve())
    assert [kwargs["cwd"] for kwargs in chat.built] == [expected]
    assert ("its .kiro folder" in capsys.readouterr().err) is falls_back


@pytest.mark.parametrize("backend", [ACP_BACKEND_KIRO, ACP_BACKEND_KAS])
def test_chat_backend_is_the_configured_backend_for_a_plain_run(project, backend):
    cfg = KiroCrewConfig()
    cfg.agent.acp_backend = backend

    assert cli_chat_work_dir.chat_backend(cfg, CLI_SESSION_KEY) == backend


def test_the_start_directory_is_resolved_as_the_run_record_resolves_it(
    monkeypatch, project, tmp_path
):
    link = tmp_path / "link"
    make_dir_link(link, project)
    monkeypatch.chdir(link)

    assert cli_chat_work_dir.chat_work_dir(ACP_BACKEND_KIRO) == project.resolve()


@pytest.mark.skipif(sys.platform == "win32", reason="Windows cannot remove a process's cwd")
@pytest.mark.parametrize("backend", [ACP_BACKEND_KIRO, ACP_BACKEND_KAS])
def test_a_start_directory_that_is_gone_falls_back_to_the_shared_workspace(
    project, capsys, backend
):
    project.rmdir()

    assert str(cli_chat_work_dir.chat_work_dir(backend)) == _shared()
    err = capsys.readouterr().err
    assert "cannot be read" in err and f"It works in {_shared()} instead." in err


@pytest.mark.parametrize("which", ["KIRO_HOME", "HOME"])
def test_a_start_directory_holding_a_kiro_home_falls_back_on_kiro_cli(
    monkeypatch, project, tmp_path, capsys, which
):
    """Its ``.kiro/settings/cli.json`` is the person's own kiro-cli defaults."""
    (project / ".kiro").mkdir()
    elsewhere = tmp_path / "elsewhere"
    (elsewhere / ".kiro").mkdir(parents=True)
    if which == "KIRO_HOME":
        kiro, home = project / ".kiro", elsewhere
    else:
        kiro, home = elsewhere / ".kiro", project
    monkeypatch.setenv("KIRO_HOME", str(kiro))
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))

    assert str(cli_chat_work_dir.chat_work_dir(ACP_BACKEND_KIRO)) == _shared()
    err = capsys.readouterr().err
    assert f"This chat does not work in {project.resolve()}: its .kiro folder" in err


def test_a_kiro_home_directory_is_worked_in_on_a_backend_that_writes_no_overlay(
    monkeypatch, project, capsys
):
    _home_kiro_is(monkeypatch, project)

    assert cli_chat_work_dir.chat_work_dir(ACP_BACKEND_KAS) == project.resolve()
    assert capsys.readouterr().err == ""


def test_a_project_with_its_own_kiro_folder_is_worked_in(project):
    (project / ".kiro" / "settings").mkdir(parents=True)

    assert cli_chat_work_dir.chat_work_dir(ACP_BACKEND_KIRO) == project.resolve()


def test_a_start_directory_the_delegated_sandbox_refuses_falls_back(monkeypatch, project, capsys):
    asked: list = []

    def refuse(work_dir):
        asked.append(work_dir)
        return "workspace overlaps the kiro agents directory. Choose another workspace."

    monkeypatch.setattr(cli_chat_work_dir, "delegated_workspace_exposes_sealed_target", refuse)

    assert str(cli_chat_work_dir.chat_work_dir(ACP_BACKEND_KIRO)) == _shared()
    assert asked == [project.resolve()]
    err = capsys.readouterr().err
    assert f"This chat cannot work in {project.resolve()}: workspace overlaps" in err
    assert f"It works in {_shared()} instead." in err


def test_a_backend_that_picks_its_route_at_spawn_keeps_the_start_directory(
    monkeypatch, project, capsys
):
    """Its own refusal at start, on a route that delegates, is the one that answers."""
    asked: list = []
    monkeypatch.setattr(
        cli_chat_work_dir, "delegated_workspace_exposes_sealed_target", asked.append
    )

    assert cli_chat_work_dir.chat_work_dir(ACP_BACKEND_KAS) == project.resolve()
    assert asked == []
    assert capsys.readouterr().err == ""
