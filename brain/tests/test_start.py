"""The one-command launcher: which programs start for each mode (pure planning, nothing runs)."""

from __future__ import annotations

import contextlib
import sys
from pathlib import Path

import pytest

from pipi_brain.tools import start
from pipi_brain.tools.start import REPO, make_plan, parse_args

DEV = str(REPO / "config" / "dev.yaml")


def plan_for(*argv: str, built: bool = True, token_needed: bool = False) -> start.Plan:
    return make_plan(parse_args(list(argv)), built=built, woz_port=8766, token_needed=token_needed)


def test_offline_starts_pet_then_the_offline_brain_with_the_panel() -> None:
    plan = plan_for("offline", "--persona", "cheerful")

    assert plan.build is False  # everything is built already
    assert plan.pet is not None and plan.pet.cwd == REPO / "desktop-pet"
    assert plan.pet.command[-1] == "."  # electron . (the built pet)
    assert plan.brain is not None
    assert plan.brain.command[:3] == [sys.executable, "-m", "pipi_brain.tools.offline_session"]
    assert plan.brain.command[3:5] == ["--config", DEV]
    assert "--woz" in plan.brain.command  # the fake robot page is served by the WoZ server
    assert plan.brain.command[-2:] == ["--persona", "cheerful"]
    assert plan.open_urls == [
        "http://127.0.0.1:8766/fake-robot/",
        "http://127.0.0.1:8766/woz/",
    ]


def test_session_runs_the_real_brain_and_passes_the_options_on() -> None:
    plan = plan_for(
        "session", "--typed", "--no-camera", "--participant", "P03", "--config", "study.yaml"
    )

    assert plan.brain is not None
    command = plan.brain.command
    assert command[:3] == [sys.executable, "-m", "pipi_brain"]
    assert "--session" in command and "--woz" in command
    assert {"--typed", "--no-camera"} <= set(command)
    assert command[command.index("--participant") + 1] == "P03"
    assert command[command.index("--config") + 1] == str(Path("study.yaml").resolve())


def test_offline_has_no_typed_flag_because_it_is_always_typed() -> None:
    plan = plan_for("offline", "--typed")

    assert plan.brain is not None and "--typed" not in plan.brain.command


def test_nothing_built_yet_means_build_first() -> None:
    assert plan_for("offline", built=False).build is True
    assert plan_for("offline", "--build").build is True


def test_the_panel_is_not_opened_when_it_needs_the_token() -> None:
    # study / demo: the token must never end up in a URL or the browser history
    plan = plan_for("session", token_needed=True)

    assert plan.open_urls == ["http://127.0.0.1:8766/fake-robot/"]
    assert any("WOZ_TOKEN" in note for note in plan.notes)


def test_robot_real_uses_alpha_mini_and_needs_no_fake_robot_page() -> None:
    plan = plan_for("offline", "--robot", "real")

    assert plan.brain is not None
    command = plan.brain.command
    assert command[command.index("--robot") + 1] == "real"
    assert plan.open_urls == ["http://127.0.0.1:8766/woz/"]  # no fake robot tab
    assert any("RIDK_REALM" in note for note in plan.notes)


def test_no_browser_option_opens_nothing() -> None:
    assert plan_for("offline", "--no-browser").open_urls == []


def test_showcase_only_runs_the_pet() -> None:
    plan = plan_for("showcase")

    assert plan.brain is None and plan.open_urls == []
    assert plan.pet is not None and plan.pet.command[-1] == "--showcase"


def test_an_unknown_mode_is_refused(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit):
        parse_args(["dance"])
    assert "invalid choice" in capsys.readouterr().err


def test_the_pet_never_inherits_electron_run_as_node() -> None:
    env = start.pet_environment({"ELECTRON_RUN_AS_NODE": "1", "PATH": "/bin"})

    assert "ELECTRON_RUN_AS_NODE" not in env and env["PATH"] == "/bin"


def test_the_brain_counts_as_up_once_its_web_server_answers_http() -> None:
    import urllib.error

    asked: list[str] = []

    def answers(url: str, timeout: float) -> object:
        asked.append(url)
        return contextlib.nullcontext()

    def refuses(url: str, timeout: float) -> object:
        raise urllib.error.URLError("connection refused")

    def needs_token(url: str, timeout: float) -> object:
        raise urllib.error.HTTPError(url, 401, "token", {}, None)  # type: ignore[arg-type]

    assert start.brain_is_up(8766, opener=answers)
    assert asked == ["http://127.0.0.1:8766/fake-robot/"]  # a real HTTP request, not a bare knock
    assert not start.brain_is_up(8766, opener=refuses)
    assert start.brain_is_up(8766, opener=needs_token)  # it answered: it is up
