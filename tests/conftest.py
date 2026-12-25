"""A made-up developer: a project and a home directory full of planted credentials."""

import hashlib
import os
import shutil
from pathlib import Path

import pytest

from installdrill import cli, managers

SECRET = "planted-credential"
COREPACK = os.environ.get("COREPACK_HOME") or os.path.expanduser("~/.cache/node/corepack")


def tree(folder: Path) -> dict[str, tuple[int, str]]:
    return {
        str(p.relative_to(folder)): (p.stat().st_mtime_ns, hashlib.sha256(p.read_bytes()).hexdigest())
        for p in folder.rglob("*")
        if p.is_file()
    }


class World:
    def __init__(self, root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        self.home, self.project = root / "home", root / "project"
        self.home.mkdir()
        self.project.mkdir()
        self.monkeypatch = monkeypatch
        self.requests: list[str] = []
        self.outputs: list[str] = []
        self.secrets_on_disk: list[str] = []
        for name in list(os.environ):
            if name.upper().startswith(("NPM_CONFIG_", "PNPM_", "UV_", "PIP_", "XDG_", "PREFIX")):
                monkeypatch.delenv(name)
        monkeypatch.setenv("HOME", str(self.home))
        monkeypatch.setenv("COREPACK_HOME", COREPACK)
        self._watch()

    def _watch(self) -> None:
        """Keeps every request, and searches every temporary project for planted credentials."""
        world = self

        class WatchedRegistry(cli.Registry):
            def __init__(self, markers: Path) -> None:
                super().__init__(markers)
                self.requests = world.requests

        original = managers.Manager.run

        def run(manager, command, case, own):  # type: ignore[no-untyped-def]
            before = dict(manager.environment(case, own))
            done = original(manager, command, case, own)
            world.outputs.append(done.output)
            world.secrets_on_disk += [k for k, v in before.items() if SECRET in v]
            for path in case.root.rglob("*"):
                if path.is_file() and not path.is_symlink() and SECRET.encode() in path.read_bytes():
                    world.secrets_on_disk.append(str(path))
            return done

        self.monkeypatch.setattr(cli, "Registry", WatchedRegistry)
        self.monkeypatch.setattr(managers.Manager, "run", run)

    def write(self, files: dict[str, str]) -> None:
        for name, text in files.items():
            path = self.home.parent / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text)

    def drill(
        self, *managers: str, checks: tuple[str, ...] = tuple(cli.CHECKS), scopes: tuple[str, ...] = ()
    ):  # type: ignore[no-untyped-def]
        return cli.drill(self.project, list(managers) or None, list(checks), list(scopes))

    def verdicts(self, manager: str, **options) -> dict[str, str]:  # type: ignore[no-untyped-def]
        report = self.drill(manager, **options)
        assert report["managers"], report["not_tested"]
        return {c["check"]: c["verdict"] for c in report["managers"][0]["checks"]}


@pytest.fixture
def world(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> World:
    return World(tmp_path.resolve(), monkeypatch)


def need(program: str) -> str:
    """Skips a test if a package manager is absent, except where CI says all must be there."""
    path = shutil.which(program)
    if not path:
        if os.environ.get("INSTALLDRILL_TEST_ALL"):
            pytest.fail(f"{program} is not installed")
        pytest.skip(f"{program} is not installed")
    return path


def need_pnpm(version: str) -> None:
    need("pnpm")
    if not (Path(COREPACK) / "v1/pnpm" / version).exists():
        if os.environ.get("INSTALLDRILL_TEST_ALL"):
            pytest.fail(f"pnpm {version} is not in the Corepack cache")
        pytest.skip(f"pnpm {version} is not in the Corepack cache")
