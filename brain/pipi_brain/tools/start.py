"""One command for everything: ``pipi offline`` / ``pipi session`` / ``pipi showcase``.

Installed with the brain (``pip install -e ".[dev,vision]"`` adds the ``pipi`` command to the
venv). Run it from any folder with the venv active:

    pipi offline --persona cheerful         # no API key: pet + fake robot + WoZ panel
    pipi session --persona cheerful         # the real session (OPENAI_API_KEY in .env)
    pipi session --config ../config/study.yaml --participant P03
    pipi showcase                           # Pipi plays every animation (presentation)

What it does, in order: builds the pet and the web pages if they are not built yet
(``--build`` forces it), starts the pet, starts the brain in this terminal (type here), opens
the fake robot page and - when it needs no token - the WoZ panel in the browser once the brain
is up, and stops the pet again when the brain ends (or on Ctrl+C). Plain Python, so it works
the same on Windows and macOS. ``python -m pipi_brain.tools.start ...`` does the same.
"""

from __future__ import annotations

import argparse
import contextlib
import os
import shutil
import signal
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
import webbrowser
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]
PET_DIR = REPO / "desktop-pet"
BUILT = (REPO / "web" / "dist" / "fake-robot", PET_DIR / "out" / "renderer")
DEFAULT_CONFIG = REPO / "config" / "dev.yaml"
WAIT_FOR_BRAIN_S = 60.0
PET_HEAD_START_S = 3.0  # the brain waits for the pet; give Electron a moment to start
STOP_TIMEOUT_S = 5.0


@dataclass(frozen=True)
class Step:
    command: list[str]
    cwd: Path


@dataclass(frozen=True)
class Plan:
    build: bool
    pet: Step | None
    brain: Step | None
    open_urls: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)


def parse_args(argv: Sequence[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(prog="pipi", description=__doc__.split("\n")[0])
    parser.add_argument("mode", choices=("offline", "session", "showcase"))
    parser.add_argument("--config", type=Path, default=DEFAULT_CONFIG)
    parser.add_argument("--persona", default=None, help="fixed persona: no persona question")
    parser.add_argument("--participant", default=None, help="participant id (log folder)")
    parser.add_argument("--typed", action="store_true", help="session: type instead of talk")
    parser.add_argument("--no-camera", action="store_true", help="never use the webcam")
    parser.add_argument(
        "--robot",
        choices=("fake", "real"),
        default=None,
        help="robot body: fake (web page) or real (Alpha Mini; RIDK_REALM in .env)",
    )
    parser.add_argument("--build", action="store_true", help="rebuild pet + web pages first")
    parser.add_argument("--no-browser", action="store_true", help="do not open browser tabs")
    return parser.parse_args(argv)


def make_plan(args: argparse.Namespace, *, built: bool, woz_port: int, token_needed: bool) -> Plan:
    """What to start for this mode (pure: nothing runs here)."""
    build = args.build or not built
    if args.mode == "showcase":
        return Plan(
            build=build, pet=Step([_npx(), "electron", ".", "--showcase"], PET_DIR), brain=None
        )
    pet = Step([_npx(), "electron", "."], PET_DIR)
    brain = Step(_brain_command(args), REPO / "brain")
    base = f"http://127.0.0.1:{woz_port}"
    if args.robot == "real":
        urls: list[str] = []
        notes = ["Real robot: Alpha Mini on, standing, online in the portal (RIDK_REALM in .env)."]
    else:
        urls = [f"{base}/fake-robot/"]
        notes = ["Fake robot page: click it once so the browser allows sound."]
    if token_needed:
        notes.append(f"WoZ panel: open {base}/woz/?token=<the WOZ_TOKEN value from .env>")
    else:
        urls.append(f"{base}/woz/")
    notes.append("Press Start in the WoZ panel (or type /start here). /help lists commands.")
    return Plan(build, pet, brain, [] if args.no_browser else urls, notes)


def _brain_command(args: argparse.Namespace) -> list[str]:
    if args.mode == "offline":
        command = [sys.executable, "-m", "pipi_brain.tools.offline_session"]
    else:
        command = [sys.executable, "-m", "pipi_brain"]
    command += ["--config", str(args.config.resolve())]
    if args.mode == "session":
        command.append("--session")
        if args.typed:
            command.append("--typed")
    command.append("--woz")  # the WoZ server also serves the fake robot page
    if args.no_camera:
        command.append("--no-camera")
    if args.robot:
        command += ["--robot", args.robot]
    if args.participant:
        command += ["--participant", args.participant]
    if args.persona:
        command += ["--persona", args.persona]
    return command


def _npx() -> str:
    return shutil.which("npx") or "npx"  # npx.cmd on Windows


def pet_environment(env: Mapping[str, str]) -> dict[str, str]:
    """Electron must start as an app: drop ELECTRON_RUN_AS_NODE (set by some IDE terminals)."""
    return {key: value for key, value in env.items() if key != "ELECTRON_RUN_AS_NODE"}


# --- running it ---------------------------------------------------------------------------


def main(argv: Sequence[str] | None = None) -> int:
    args = parse_args(argv)
    try:
        from pipi_brain.config import ConfigError, load_config

        loaded = load_config(args.config)
    except ConfigError as exc:
        print(f"Config error: {exc}", file=sys.stderr)
        return 2
    woz = loaded.app.woz
    plan = make_plan(
        args,
        built=all(path.exists() for path in BUILT),
        woz_port=woz.port,
        # The panel asks for the token whenever one is set (also on 127.0.0.1): then it is
        # not opened automatically, so the token never ends up in a URL or browser history.
        token_needed=loaded.secrets.woz_token is not None,
    )
    if plan.build and _run_build() != 0:
        return 1
    return _run(plan, woz.port)


def _run_build() -> int:
    npm = shutil.which("npm") or "npm"
    print("Building the pet and the web pages (npm run build) ...", flush=True)
    return subprocess.call([npm, "run", "build"], cwd=REPO)


def _run(plan: Plan, port: int) -> int:
    pet = _start_pet(plan.pet) if plan.pet is not None else None
    try:
        if plan.brain is None:  # showcase: the pet is the whole show
            return pet.wait() if pet is not None else 0
        time.sleep(PET_HEAD_START_S)
        for note in plan.notes:
            print(note, flush=True)
        if plan.open_urls:
            threading.Thread(target=_open_when_up, args=(port, plan.open_urls), daemon=True).start()
        return subprocess.call(plan.brain.command, cwd=plan.brain.cwd)
    except KeyboardInterrupt:
        return 130
    finally:
        if pet is not None:
            _stop_tree(pet)


def _start_pet(step: Step) -> subprocess.Popen[bytes]:
    print("Starting the desktop pet ...", flush=True)
    extra: dict[str, object] = (
        {"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP}  # type: ignore[attr-defined]
        if sys.platform == "win32"
        else {"start_new_session": True}
    )
    return subprocess.Popen(  # noqa: S603 - fixed program, no shell
        step.command, cwd=step.cwd, env=pet_environment(os.environ), **extra
    )


def brain_is_up(port: int, *, opener: Callable[..., object] = urllib.request.urlopen) -> bool:
    """True once the brain's web server answers a real HTTP request (any status).

    A bare TCP knock (connect + close) made the brain's websocket server print a long
    "opening handshake failed" traceback in the experimenter's terminal.
    """
    try:
        with opener(f"http://127.0.0.1:{port}/fake-robot/", timeout=1):  # type: ignore[attr-defined]
            return True
    except urllib.error.HTTPError:  # it answered (e.g. the WoZ panel wants its token): it is up
        return True
    except (urllib.error.URLError, OSError):
        return False


def _open_when_up(port: int, urls: list[str]) -> None:
    """Open the browser tabs as soon as the brain's web server answers."""
    deadline = time.monotonic() + WAIT_FOR_BRAIN_S
    while time.monotonic() < deadline:
        if brain_is_up(port):
            for url in urls:
                webbrowser.open(url)
            return
        time.sleep(0.5)


def _stop_tree(process: subprocess.Popen[bytes]) -> None:
    """Stop the pet and everything it started (npx -> electron -> helpers)."""
    if process.poll() is not None:
        return
    if sys.platform == "win32":
        subprocess.call(["taskkill", "/T", "/F", "/PID", str(process.pid)])  # noqa: S607
        return
    with contextlib.suppress(ProcessLookupError):
        os.killpg(process.pid, signal.SIGTERM)
    try:
        process.wait(STOP_TIMEOUT_S)
    except subprocess.TimeoutExpired:
        with contextlib.suppress(ProcessLookupError):
            os.killpg(process.pid, signal.SIGKILL)


if __name__ == "__main__":
    sys.exit(main())
