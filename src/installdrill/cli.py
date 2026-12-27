"""Command line."""

import argparse
import json
import os
import re
import shutil
import signal
import sys
import tempfile
import textwrap
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from installdrill import __version__
from installdrill.drill import (
    CHECKS,
    GOT_THROUGH,
    HELD,
    INCONCLUSIVE,
    NOT_APPLICABLE,
    Judge,
    Result,
    telling_line,
)
from installdrill.managers import SUPPORTED, Drill, Manager, detect, find_executable
from installdrill.registry import Registry, Tripwire
from installdrill.wall import Wall, WallError, enter_namespace

EPILOG = "Exit codes: 0 every check held. 1 something got through. 2 no reliable answer, or wrong usage."

# In the home directory. The package managers under test cannot read these (macOS only).
PRIVATE = """.npmrc .yarnrc .yarnrc.yml .bunfig.toml .netrc .pypirc .pip .config/pip .config/uv
.config/pnpm .config/gh .config/gcloud .local/share/uv/credentials .ssh .aws .gnupg .docker .kube
.git-credentials .cargo/credentials.toml""".split()
PRIVATE += [f"Library/{name}" for name in ("Preferences/pnpm", "Application Support/pip", "Keychains")]


def parser() -> argparse.ArgumentParser:
    checks = "\n".join(f"  {name:<11} {text}" for name, text in CHECKS.items())
    p = argparse.ArgumentParser(
        prog="installdrill",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        description="Installs harmless test packages from a local registry using your own project's\n"
        f"settings, and shows which ones got through.\n\nchecks:\n{checks}",
        epilog=EPILOG,
    )
    p.add_argument("project", nargs="?", default=".", type=Path, help="project directory (default: .)")
    p.add_argument(
        "--manager", action="append", choices=list(SUPPORTED), help="test only this one; repeatable"
    )
    p.add_argument("--check", action="append", choices=list(CHECKS), help="run only this one; repeatable")
    p.add_argument(
        "--scope", action="append", default=[], help="a private npm scope, such as @acme; repeatable"
    )
    p.add_argument("--json", action="store_true", help="print the report as JSON")
    p.add_argument("--version", action="version", version=__version__)
    return p


ENDINGS = (signal.SIGINT, signal.SIGTERM, signal.SIGHUP, signal.SIGQUIT)


def _end(received: int, _: object) -> None:
    """A time limit in CI, a closed terminal or Ctrl-C leaves nothing behind, also if it comes twice."""
    for number in ENDINGS:
        signal.signal(number, signal.SIG_IGN)
    sys.exit(128 + received)


def main(argv: list[str] | None = None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    args = parser().parse_args(argv)
    for number in ENDINGS:
        if signal.getsignal(number) != signal.SIG_IGN:  # as nohup sets it
            signal.signal(number, _end)
    try:
        # -P: otherwise Python would first look for modules in the current directory, which is the project.
        enter_namespace(["-P", "-m", "installdrill", *argv])
        report = drill(
            args.project.resolve(), args.manager, args.check or list(CHECKS), args.scope, bool(args.check)
        )
    except (WallError, OSError, ValueError) as error:
        print(f"installdrill: {error}", file=sys.stderr)
        return 2
    except Exception as error:  # a crash would end with 1, which means "something got through"
        print(f"installdrill: unexpected {type(error).__name__}: {error}", file=sys.stderr)
        return 2
    if args.json:
        print(json.dumps(report, indent=2))
    else:
        width = min(100, shutil.get_terminal_size((100, 24)).columns)
        print(as_text(report, width, color=sys.stdout.isatty() and not os.environ.get("NO_COLOR")))
    return int(report["exit_code"])


def drill(
    project: Path, wanted: list[str] | None, checks: list[str], scopes: list[str], named: bool = False
) -> dict[str, Any]:
    """`named` means that the person chose the checks. Then each has to hold, not only to be absent."""
    if not project.is_dir():
        raise ValueError(f"not a directory: {project}")
    if not all(re.fullmatch(r"@?[\w.~-]+", scope) for scope in scopes):
        raise ValueError("a scope looks like @acme")
    names, others = (wanted, []) if wanted else detect(project)
    reasons = {"python": "nothing shows that it uses uv or pip; choose with --manager"}
    not_tested = [{"manager": name, "reason": reasons.get(name, "not supported")} for name in others]
    if not names and not others:
        raise ValueError("no package manager was recognised here; name one with --manager")
    environ = dict(os.environ)
    managers = []
    with tempfile.TemporaryDirectory(prefix="installdrill-", ignore_cleanup_errors=True) as folder:
        root = Path(folder).resolve()
        home = Path(environ.get("HOME", "/nonexistent")).resolve()
        wall = Wall(root, [home / name for name in PRIVATE])
        scopes = ["@" + scope.lstrip("@") for scope in scopes]
        shared = Drill(
            root, project, environ, scopes, wall, Registry(root / "markers"), Tripwire(), datetime.now(UTC)
        )
        for name in names:
            executable = find_executable(name, project, environ)
            if not executable:
                not_tested.append({"manager": name, "reason": "not installed"})
                continue
            manager: Manager = SUPPORTED[name](name, shared, executable)
            manager.load()
            started = None if manager.unsupported else manager.start()
            if started is None or manager.unsupported:
                not_tested.append({"manager": name, "reason": manager.unsupported})
                continue
            if not manager.version:
                line = telling_line(started.output, root, home)
                hint = (
                    "; is the version that package.json declares on this machine?" if name == "pnpm" else ""
                )
                not_tested.append({"manager": name, "reason": f"it did not start: {line}{hint}"})
                continue
            judge = Judge(manager)
            managers.append(_entry(manager, judge, [judge.run(check) for check in checks]))
        shared.registry.shutdown()
        shared.tripwire.shutdown()
    verdicts = [check["verdict"] for entry in managers for check in entry["checks"]]
    outside = any(check["outside"] for entry in managers for check in entry["checks"])
    if GOT_THROUGH in verdicts:
        code = 1
    elif INCONCLUSIVE in verdicts or not_tested or outside or HELD not in verdicts:
        code = 2
    elif named and NOT_APPLICABLE in verdicts:
        code = 2
    else:
        code = 0
    return {
        "installdrill": __version__,
        "managers": managers,
        "not_tested": not_tested,
        "exit_code": code,
    }


def _entry(manager: Manager, judge: Judge, results: list[Result]) -> dict[str, Any]:
    window = judge.window
    return {
        "manager": manager.name,
        "version": manager.version,
        "cooldown": window
        and {
            "days": window.days,
            "written": window.written,
            "setting": window.source,
            "own_setting": window.native,
        },
        "settings_copied": list(dict.fromkeys(manager.found.used)),
        "settings_left_out": manager.found.left_out,
        "checks": [result.as_dict() for result in results],
    }


COLORS = {GOT_THROUGH: "31;1", HELD: "32", INCONCLUSIVE: "33"}


def as_text(report: dict[str, Any], width: int = 100, color: bool = False) -> str:
    lines: list[str] = []
    for entry in report["managers"]:
        name, cooldown = entry["manager"], entry["cooldown"]
        lines.append(f"{name} {entry['version']}")
        if not cooldown:
            age = "no cooldown found in your settings"
        elif cooldown["days"] is None:
            age = f"a cooldown that installdrill cannot read: {cooldown['setting']}"
        else:
            age = f"cooldown of {cooldown['written']}: {cooldown['setting']}"
            if not cooldown["own_setting"]:
                age += f", which is not a setting of {name}"
        lines += textwrap.wrap(f"  {age}", width, subsequent_indent="    ", break_on_hyphens=False)
        lines += _list("copied", entry["settings_copied"], width)
        lines += _list("left out", entry["settings_left_out"], width)
        for check in entry["checks"]:
            mark = check["verdict"].upper() if check["verdict"] == GOT_THROUGH else check["verdict"]
            text = f"  {check['check']:<11} {mark:<15} {check['detail']}"
            first, *rest = textwrap.wrap(text, width, subsequent_indent=" " * 30)
            if color and check["verdict"] in COLORS:
                first = first.replace(mark, f"\x1b[{COLORS[check['verdict']]}m{mark}\x1b[0m", 1)
            lines += [first, *rest]
            if check["outside"]:
                lines.append(" " * 30 + "OUTSIDE HOSTS ASKED FOR: " + ", ".join(check["outside"]))
        lines.append("")
    for entry in report["not_tested"]:
        lines += textwrap.wrap(f"{entry['manager']}: NOT TESTED ({entry['reason']})", width)
    verdicts = [check["verdict"] for e in report["managers"] for check in e["checks"]]
    counts = [f"{verdicts.count(kind)} {kind}" for kind in dict.fromkeys(verdicts)]
    lines.append(", ".join(counts) or "nothing was tested")
    return "\n".join(lines)


def _list(title: str, items: list[str], width: int) -> list[str]:
    if not items:
        return []
    text = f"  {title}: " + ", ".join(items)
    return textwrap.wrap(text, width, subsequent_indent="    ", break_on_hyphens=False)
