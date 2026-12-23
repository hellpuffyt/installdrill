"""How to prepare, run and inspect each supported package manager."""

import json
import os
import shutil
import sys
import tempfile
import tomllib
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, ClassVar

from installdrill import settings
from installdrill.registry import Registry, Tripwire
from installdrill.settings import Settings, Window
from installdrill.wall import Finished, Wall

INSTALL, FROZEN, RUN = "install", "frozen", "run"


@dataclass
class Drill:
    """Everything the package managers share during one run of the tool."""

    root: Path
    project: Path
    environ: dict[str, str]
    scopes: list[str]
    wall: Wall
    registry: Registry
    tripwire: Tripwire
    now: datetime

    @property
    def home(self) -> Path:
        return Path(self.environ.get("HOME", "/nonexistent"))

    def text(self, path: Path) -> str:
        try:
            return path.read_text(errors="replace")
        except (FileNotFoundError, NotADirectoryError):
            return ""


@dataclass
class Case:
    """One temporary project with its own home directory and caches."""

    root: Path

    def __post_init__(self) -> None:
        for name in ("home", "project", "tmp"):
            (self.root / name).mkdir()

    @property
    def project(self) -> Path:
        return self.root / "project"

    def write(self, files: dict[str, str]) -> None:
        for name, text in files.items():
            path = self.root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text)


@dataclass
class Manager:
    name: str
    drill: Drill
    executable: str
    found: Settings = field(default_factory=Settings)
    files: dict[str, str] = field(default_factory=dict)  # the developer's settings
    env: dict[str, str] = field(default_factory=dict)
    open_files: dict[str, str] = field(default_factory=dict)  # every protection off
    version: str = ""

    actions: ClassVar[tuple[str, ...]] = (INSTALL, FROZEN, RUN)
    lockfile: ClassVar[str] = ""

    def load(self) -> None:
        raise NotImplementedError

    def command(self, action: str, package: str) -> list[str]:
        raise NotImplementedError

    def shown(self, action: str, package: str) -> str:
        command = self.command(action, package)
        return " ".join([Path(command[0]).name, *command[1:]])

    def lock_command(self) -> list[str]:
        raise NotImplementedError

    def project_files(self, dependency: str | None, own: bool, version: str = "") -> dict[str, str]:
        """The generated project. `own` means: with the developer's settings."""
        raise NotImplementedError

    def arrived(self, case: Case, package: str) -> str | None:
        """The version found on disk. What the package manager says about itself is not used."""
        raise NotImplementedError

    def window(self) -> Window | None:
        return settings.window(self.name, self.found.values, self.drill.now)

    def new_case(self) -> Case:
        return Case(Path(tempfile.mkdtemp(prefix="case-", dir=self.drill.root)))

    def environment(self, case: Case, own: bool) -> dict[str, str]:
        """Built from nothing, so a credential in the developer's environment cannot get in."""
        real, home = self.drill.environ, case.root / "home"
        cache = real.get("XDG_CACHE_HOME") or str(self.drill.home / ".cache")
        env = {name: real[name] for name in ("PATH", "LANG", "LC_ALL", "CI") if name in real}
        env |= {
            "HOME": str(home),
            "TMPDIR": str(case.root / "tmp"),
            "XDG_CONFIG_HOME": str(home / ".config"),
            "XDG_CACHE_HOME": str(home / ".cache"),
            "XDG_DATA_HOME": str(home / ".local/share"),
            "XDG_STATE_HOME": str(home / ".local/state"),
            "XDG_CONFIG_DIRS": str(home / "system"),
            # Corepack may use package managers it already has, and may not fetch another one.
            "COREPACK_HOME": real.get("COREPACK_HOME") or f"{cache}/node/corepack",
            "COREPACK_ENABLE_NETWORK": "0",
            "COREPACK_ENABLE_AUTO_PIN": "0",
            "COREPACK_DEFAULT_TO_LATEST": "0",
            "PYTHONDONTWRITEBYTECODE": "1",
        }
        for name in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY"):
            env[name] = env[name.lower()] = self.drill.tripwire.url
        env["NO_PROXY"] = env["no_proxy"] = "127.0.0.1,localhost"
        return env | (self.env if own else {})

    def run(self, command: list[str], case: Case, own: bool) -> Finished:
        return self.drill.wall.run(command, case.project, self.environment(case, own))

    def trusted(self, *names: str) -> str | None:
        """A program from the PATH that is not a file of the project, for `ask`."""
        folders = [
            folder
            for folder in self.drill.environ.get("PATH", "").split(os.pathsep)
            if folder and not Path(folder).resolve().is_relative_to(self.drill.project)
        ]
        found = (shutil.which(name, path=os.pathsep.join(folders)) for name in names)
        return next((program for program in found if program), None)

    def ask(self, command: list[str], case: Case, **extra: str) -> str | None:
        """Asks a package manager about its real settings. The answer stays in this process.

        It can read the real home directory, so it must be a `trusted` program.
        """
        real = self.drill.environ | extra
        env = {k: v for k, v in real.items() if k.upper().startswith(("PIP_", "NPM_CONFIG_"))}
        env |= {"PATH": real.get("PATH", ""), "HOME": str(self.drill.home), "TMPDIR": str(case.root / "tmp")}
        env |= {k: real[k] for k in ("XDG_CONFIG_HOME", "XDG_DATA_HOME", "VIRTUAL_ENV") if k in real}
        env |= {"npm_config_cache": str(case.root / "tmp"), "npm_config_update_notifier": "false"}
        env |= {"PYTHONDONTWRITEBYTECODE": "1"}
        done = self.drill.wall.run(command, case.project, env, reading=True)
        return done.output if done.code == 0 else None

    def start(self) -> Finished:
        """Asks for the version inside the wall, where an absent version cannot be downloaded."""
        case = self.new_case()
        case.write(self.project_files(None, own=True))
        done = self.run([self.executable, "--version"], case, own=True)
        words = done.output.split()
        if done.code == 0 and words:
            self.version = words[1] if self.name in ("uv", "pip") else words[-1]
        return done


class Node(Manager):
    """npm and pnpm. Both read .npmrc, and the drill lets each decide what it obeys."""

    base: dict[str, Any]

    def load(self) -> None:
        drill, registry, found = self.drill, self.drill.registry.url, self.found
        self.env = settings.npm_environment(drill.environ, registry, found)
        project = drill.project
        npm = self.trusted("npm")
        answer = (npm and self.ask([npm, "config", "get", "globalconfig"], self.new_case())) or ""
        global_file = Path(answer.strip().splitlines()[-1]) if answer.strip() else Path("/nonexistent")
        given = {k.lower(): v for k, v in drill.environ.items()}.get("npm_config_userconfig")
        config = drill.environ.get("XDG_CONFIG_HOME")
        usual = "Library/Preferences" if sys.platform == "darwin" else ".config"
        pnpm = (Path(config) if config else drill.home / usual) / "pnpm"

        def yaml(path: Path, place: str) -> str:
            before = found.npm_registry
            text = settings.pnpm_yaml(drill.text(path), place, registry, found)
            if self.name == "npm":  # it does not read this file
                found.npm_registry = before
            return text

        def npmrc(path: Path, place: str) -> str:
            return settings.npmrc(drill.text(path), place, registry, found)

        self.files = {}
        if (project / "pnpm-workspace.yaml").exists():
            text = yaml(project / "pnpm-workspace.yaml", "pnpm-workspace.yaml")
            self.files["project/pnpm-workspace.yaml"] = text
        source = drill.text(project / "package.json")
        self.base = settings.package_json(source, found) if source else {}
        self.files["project/.npmrc"] = npmrc(project / ".npmrc", "project .npmrc")
        if (pnpm / "config.yaml").exists():
            self.files["home/.config/pnpm/config.yaml"] = yaml(pnpm / "config.yaml", "pnpm config.yaml")
        if (pnpm / "rc").exists():
            self.files["home/.config/pnpm/rc"] = npmrc(pnpm / "rc", "pnpm rc")
        user = Path(given) if given else drill.home / ".npmrc"
        self.files["home/.npmrc"] = npmrc(user, "user .npmrc")
        self.files["home/global-npmrc"] = npmrc(global_file, "global npmrc")
        for name in (".pnpmfile.cjs", ".pnpmfile.mjs"):
            if (project / name).exists():
                found.drop("project", name.lstrip("."))
        if self.name == "npm":
            found.doubts = [note for note in found.doubts if "pnpm" not in note]
        # The same address in every file, so that it does not matter which one is read.
        default = found.npm_registry or f"{registry}/npm/"
        for name in self.files:
            if not name.endswith("yaml"):
                self.files[name] += f"registry={default}\n"
        plain = f"registry={registry}/npm/\n"
        self.open_files = {
            "project/.npmrc": plain + "dangerously-allow-all-scripts=true\n",
            "home/.npmrc": plain,
            "home/global-npmrc": plain,
            "project/pnpm-workspace.yaml": "packages: ['.']\nminimumReleaseAge: 0\n"
            "dangerouslyAllowAllBuilds: true\n",
        }

    def environment(self, case: Case, own: bool) -> dict[str, str]:
        home = case.root / "home"
        return (
            super().environment(case, own)
            | {
                "npm_config_userconfig": str(home / ".npmrc"),
                "npm_config_globalconfig": str(home / "global-npmrc"),
                "npm_config_cache": str(home / ".npm"),
                "npm_config_prefix": str(home / "prefix"),
                "npm_config_update_notifier": "false",
            }
            | {
                # The usual pauses before a second and third try are 10 and 60 seconds.
                f"{prefix}_config_fetch_retry_{limit}timeout": "200"
                for prefix in ("npm", "pnpm")
                for limit in ("min", "max")
            }
        )

    def project_files(self, dependency: str | None, own: bool, version: str = "") -> dict[str, str]:
        manifest = {"name": "installdrill-project", "version": "1.0.0", "private": True}
        # The declared version of the package manager decides what is tested, so it is always kept.
        manifest |= {k: v for k, v in self.base.items() if own or k in ("packageManager", "devEngines")}
        if dependency:
            manifest["dependencies"] = {dependency: version or "^1.0.0"}
        files = dict(self.files if own else self.open_files)
        return files | {"project/package.json": json.dumps(manifest, indent=2)}

    def arrived(self, case: Case, package: str) -> str | None:
        for path in case.root.rglob(f"node_modules/{package}/package.json"):
            return str(json.loads(path.read_text())["version"])
        return None


class Npm(Node):
    lockfile = "package-lock.json"

    def command(self, action: str, package: str) -> list[str]:
        if action == INSTALL:
            return [self.executable, "install", package]
        if action == FROZEN:
            return [self.executable, "ci"]
        return [str(Path(self.executable).with_name("npx")), "--yes", package]

    def lock_command(self) -> list[str]:
        return [self.executable, "install", "--package-lock-only"]


class Pnpm(Node):
    lockfile = "pnpm-lock.yaml"

    def command(self, action: str, package: str) -> list[str]:
        if action == INSTALL:
            return [self.executable, "add", "--ignore-workspace-root-check", package]
        if action == FROZEN:
            return [self.executable, "install", "--frozen-lockfile"]
        return [self.executable, "dlx", package]

    def lock_command(self) -> list[str]:
        return [self.executable, "install", "--lockfile-only"]


def _installed(folder: Path, package: str) -> str | None:
    for path in folder.rglob(f"{package.replace('-', '_')}-*.dist-info"):
        return path.name.removesuffix(".dist-info").rsplit("-", 1)[1]
    return None


class Uv(Manager):
    lockfile = "uv.lock"
    pyproject_table = ""

    def load(self) -> None:
        drill, registry, found = self.drill, self.drill.registry.url, self.found
        found.family = "uv"
        self.env = settings.uv_environment(drill.environ, found)
        project = drill.project
        config = Path(drill.environ.get("XDG_CONFIG_HOME") or drill.home / ".config")
        stand_in = f'[[index]]\nurl = "{registry}/pypi/"\ndefault = true\n'
        self.open_files = {"home/system/uv/uv.toml": stand_in}
        only = drill.environ.get("UV_CONFIG_FILE")
        if only or drill.environ.get("UV_NO_CONFIG", "").lower() in ("1", "true", "t", "yes", "y", "on"):
            # uv then ignores every other settings file, and so does the drill.
            self.files = dict(self.open_files)
            found.used.append(f"{'UV_CONFIG_FILE' if only else 'UV_NO_CONFIG'} (environment)")
            if only:
                table = settings.uv_file(Path(only).read_text(), False)
                text = settings.uv_table(table, "UV_CONFIG_FILE", registry, found)
                self.files["home/.config/uv/uv.toml"] = text.replace("[[INDEX]]", "[[index]]")
            found.public_index = found.public_index or not found.default_index
            return
        # uv uses uv.toml and ignores [tool.uv] if both exist.
        if (project / "uv.toml").exists():
            table = settings.uv_file(drill.text(project / "uv.toml"), False)
            text = settings.uv_table(table, "project uv.toml", registry, found)
            self.files["project/uv.toml"] = text.replace("[[INDEX]]", "[[index]]")
        elif (project / "pyproject.toml").exists():
            table = settings.uv_file(drill.text(project / "pyproject.toml"), True)
            text = settings.uv_table(table, "pyproject.toml", registry, found)
            self.pyproject_table = "[tool.uv]\n" + text.replace("[[INDEX]]", "[[tool.uv.index]]")
        user = settings.uv_file(drill.text(config / "uv/uv.toml"), False)
        user_text = settings.uv_table(user, "user uv.toml", registry, found)
        system_file = Path("/etc/uv/uv.toml")
        for folder in drill.environ.get("XDG_CONFIG_DIRS", "").split(":"):
            if folder and (Path(folder) / "uv/uv.toml").exists():
                system_file = Path(folder) / "uv/uv.toml"
                break
        system = settings.uv_file(drill.text(system_file), False)
        system_text = settings.uv_table(system, "system uv.toml", registry, found)
        if not found.default_index:
            found.public_index = True
        # The last default index stands in for pypi.org, which uv would use by itself.
        self.files["home/.config/uv/uv.toml"] = user_text.replace("[[INDEX]]", "[[index]]")
        self.files["home/system/uv/uv.toml"] = system_text.replace("[[INDEX]]", "[[index]]") + stand_in

    def environment(self, case: Case, own: bool) -> dict[str, str]:
        fixed = {"UV_PYTHON_DOWNLOADS": "never", "UV_PYTHON": sys.executable, "UV_NO_PROGRESS": "1"}
        return super().environment(case, own) | fixed

    def command(self, action: str, package: str) -> list[str]:
        if action == INSTALL:
            return [self.executable, "add", package]
        if action == FROZEN:
            return [self.executable, "sync", "--frozen"]
        return [str(Path(self.executable).with_name("uvx")), package]

    def lock_command(self) -> list[str]:
        return [self.executable, "lock"]

    def project_files(self, dependency: str | None, own: bool, version: str = "") -> dict[str, str]:
        wanted = f"=={version}" if version else ">=1,<2"
        needs = f'["{dependency}{wanted}"]' if dependency else "[]"
        text = (
            '[project]\nname = "installdrill-project"\nversion = "1.0.0"\n'
            f'requires-python = ">=3.8"\ndependencies = {needs}\n'
        )
        files = dict(self.files if own else self.open_files)
        return files | {"project/pyproject.toml": text + (self.pyproject_table if own else "")}

    def arrived(self, case: Case, package: str) -> str | None:
        return _installed(case.project / ".venv", package)


class Pip(Manager):
    actions = (INSTALL, FROZEN)
    options: list[str]

    def load(self) -> None:
        self.found.family = "pip"
        # The project's own pip is not asked, because it could be any program. A settings file in its
        # environment has priority over the user's, just like PIP_CONFIG_FILE.
        pip, extra = self.trusted("pip3", "pip"), {}
        own = Path(self.executable).parent.parent / "pip.conf"
        if own.exists() and "PIP_CONFIG_FILE" not in self.drill.environ:
            extra = {"PIP_CONFIG_FILE": str(own)}
        listed = self.ask([pip, "config", "list"], self.new_case(), **extra) if pip else None
        if listed is None:
            listed = ""
            self.found.drop("could not be read", "pip-configuration")
        requirements = self.drill.text(self.drill.project / "requirements.txt")
        self.env, self.options = settings.pip_settings(
            listed, requirements, self.drill.registry.url, self.found
        )

    def environment(self, case: Case, own: bool) -> dict[str, str]:
        fixed = {"PIP_CONFIG_FILE": os.devnull, "PIP_DISABLE_PIP_VERSION_CHECK": "1", "PIP_NO_INPUT": "1"}
        fixed["PIP_CACHE_DIR"] = str(case.root / "home/pip-cache")
        index = {} if own else {"PIP_INDEX_URL": f"{self.drill.registry.url}/pypi/"}
        return super().environment(case, own) | fixed | index

    def command(self, action: str, package: str) -> list[str]:
        return [self.executable, "install", "--target", "site", "-r", "requirements.txt"]

    def project_files(self, dependency: str | None, own: bool, version: str = "") -> dict[str, str]:
        needs = f"{dependency or ''}{f'=={version}' if version else ''}"
        lines = [*(self.options if own else []), needs]
        return {"project/requirements.txt": "\n".join(lines) + "\n"}

    def arrived(self, case: Case, package: str) -> str | None:
        return _installed(case.project / "site", package)


SUPPORTED: dict[str, Callable[..., Manager]] = {"npm": Npm, "pnpm": Pnpm, "uv": Uv, "pip": Pip}


def find_executable(name: str, project: Path, environ: dict[str, str]) -> str | None:
    if name == "pip":
        for folder in (".venv", "venv"):
            own = project / folder / "bin/pip"
            if own.exists():
                return str(own)
        return shutil.which("pip3", path=environ.get("PATH")) or shutil.which("pip", path=environ.get("PATH"))
    return shutil.which(name, path=environ.get("PATH"))


def detect(project: Path) -> tuple[list[str], list[str]]:
    """Returns the package managers this project shows signs of: supported ones, and others."""

    def has(*names: str) -> bool:
        return any((project / name).exists() for name in names)

    declared = ""
    if has("package.json"):
        manifest = json.loads((project / "package.json").read_text())
        declared = str(manifest.get("packageManager", "")).partition("@")[0]
    others = {
        "yarn": has("yarn.lock", ".yarnrc.yml", ".yarnrc") or declared == "yarn",
        "bun": has("bun.lock", "bun.lockb", "bunfig.toml") or declared == "bun",
        "deno": has("deno.json", "deno.jsonc", "deno.lock"),
        "poetry": has("poetry.lock"),
        "pdm": has("pdm.lock"),
        "pipenv": has("Pipfile"),
        "cargo": has("Cargo.toml"),
        "go": has("go.mod"),
        "bundler": has("Gemfile"),
        "composer": has("composer.json"),
    }
    pnpm = has("pnpm-lock.yaml", "pnpm-workspace.yaml") or declared == "pnpm"
    other_node = pnpm or others["yarn"] or others["bun"]
    pyproject = (
        settings.uv_file((project / "pyproject.toml").read_text(), True) if has("pyproject.toml") else {}
    )
    signs = {
        "npm": has("package-lock.json", "npm-shrinkwrap.json")
        or declared == "npm"
        or (has("package.json", ".npmrc") and not other_node),
        "pnpm": pnpm,
        "uv": has("uv.lock", "uv.toml") or bool(pyproject),
        "pip": has("requirements.txt"),
    }
    found = [n for n, sign in signs.items() if sign], [n for n, sign in others.items() if sign]
    if not {"uv", "pip", "poetry", "pdm", "pipenv"} & {*found[0], *found[1]}:
        tables = tomllib.loads((project / "pyproject.toml").read_text()) if has("pyproject.toml") else {}
        if (
            {"project", "build-system"} & tables.keys()
            or has("setup.py")
            or any(project.glob("requirements*.txt"))
        ):
            found[1].append("python")
    return found
