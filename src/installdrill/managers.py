"""How to prepare, run and inspect each supported package manager."""

import json
import os
import re
import shutil
import sys
import tempfile
import tomllib
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime
from functools import cached_property
from pathlib import Path
from typing import Any, ClassVar

from installdrill import settings
from installdrill.registry import Registry, Tripwire
from installdrill.settings import Settings, Window
from installdrill.wall import Finished, Wall

# Variables that decide where npm, pip and uv look for their settings files.
ASKED_WITH = ("XDG_CONFIG_HOME", "XDG_CONFIG_DIRS", "XDG_DATA_HOME", "PREFIX", "DESTDIR")
INSTALL, FROZEN, RUN = "install", "frozen", "run"
MANIFESTS = ("package.json", "package.yaml", "package.json5")  # only pnpm reads the last two
WORKSPACES = ("pnpm-workspace.yaml", "pnpm-workspace.yml", "pnpm-workspaces.yaml", "pnpm-workspaces.yml")
SETTINGS_FILES = (*MANIFESTS, *WORKSPACES, ".npmrc", "uv.toml", "pyproject.toml")
PNPMFILES = (".pnpmfile.cjs", ".pnpmfile.mjs", "pnpmfile.cjs", "pnpmfile.mjs")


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

    @cached_property
    def enclosing(self) -> Path:
        """The outermost directory below the home directory that looks like part of the project."""
        outermost, home = self.project, self.home.resolve()
        for folder in self.project.parents:
            if folder == home or folder in home.parents:
                break
            if any((folder / name).exists() for name in (".git", "node_modules", *SETTINGS_FILES)):
                outermost = folder
        return outermost

    @cached_property
    def trusted_path(self) -> str:
        """The PATH without directories that belong to the project."""
        folders = []
        for name in self.environ.get("PATH", "").split(os.pathsep):
            folder = Path(name)
            real = folder.resolve()
            inside = real.is_relative_to(self.enclosing) or "node_modules" in (
                folder.parent.name,
                real.parent.name,
            )
            if folder.is_absolute() and not inside:
                folders.append(name)
        return os.pathsep.join(folders)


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
    started: bool = False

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
            # pip asks `rustc` for its version. rustup may not download a toolchain to answer that.
            "RUSTUP_AUTO_INSTALL": "0",
            "PYTHONDONTWRITEBYTECODE": "1",
        }
        for name in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY"):
            env[name] = env[name.lower()] = self.drill.tripwire.url
        env["NO_PROXY"] = env["no_proxy"] = "127.0.0.1,localhost"
        return env | (self.env if own else {})

    def run(self, command: list[str], case: Case, own: bool) -> Finished:
        return self.drill.wall.run(command, case.project, self.environment(case, own))

    def text(self, path: Path, place: str) -> str:
        """The text of a settings file. One that is not plain UTF-8 is a doubt."""
        try:
            data = path.read_bytes()
        except (FileNotFoundError, NotADirectoryError):
            return ""
        text = data.decode(errors="replace")
        if "\ufffd" in text or "\0" in text:
            self.found.doubt(f"a file that is not UTF-8 text ({place})")
        return text

    def trusted(self, *names: str) -> str | None:
        """A program from the PATH that does not belong to the project, for `ask`."""
        found = (shutil.which(name, path=self.drill.trusted_path or "/nonexistent") for name in names)
        return next((program for program in found if program), None)

    def ask(self, command: list[str], case: Case, folder: Path | None = None) -> str | None:
        """Asks a package manager about its real settings. The answer stays in this process.

        It runs in `folder`, or in an empty project. It can read the real home directory, so it must
        be a `trusted` program.
        """
        real = self.drill.environ
        env = {k: v for k, v in real.items() if k.upper().startswith(("PIP_", "NPM_CONFIG_", "UV_"))}
        env |= {"PATH": self.drill.trusted_path, "HOME": str(self.drill.home)}
        env |= {k: real[k] for k in ASKED_WITH if k in real}
        for name in ASKED_WITH:
            value = real.get(name, "")
            parts = value.split(":") if name == "XDG_CONFIG_DIRS" else [value]
            if any(part and not part.startswith("/") for part in parts):
                self.found.doubt(f"{name}, which is a relative path (environment)")
        env |= {"npm_config_cache": str(case.root / "tmp"), "npm_config_update_notifier": "false"}
        env |= {"PYTHONDONTWRITEBYTECODE": "1", "TMPDIR": str(case.root / "tmp")}
        done = self.drill.wall.run(command, folder or case.project, env, reading=True)
        return done.output if done.code == 0 else None

    @property
    def unsupported(self) -> str:
        """Why this version is not tested, if that is known. Asked before and after `start`."""
        return ""

    def start(self) -> Finished:
        """Asks for the version inside the wall, where an absent version cannot be downloaded."""
        case = self.new_case()
        case.write(self.project_files(None, own=True))
        done = self.run([self.executable, "--version"], case, own=True)
        self.started = True
        words = done.output.split()
        if done.code == 0 and words:
            version = words[1:2] if self.name in ("uv", "pip") else words[-1:]
            # Printed in the report, so nothing that a terminal could obey may be in it.
            self.version = version[0] if version and re.fullmatch(r"[\w.+-]{1,50}", version[0], re.A) else ""
        return done


class Node(Manager):
    """npm and pnpm. Both read .npmrc, and the drill lets each decide what it obeys."""

    base: dict[str, Any]

    def load(self) -> None:
        drill, registry, found = self.drill, self.drill.registry.url, self.found
        self.env = settings.npm_environment(self.name, drill.environ, registry, found)
        project = drill.project
        npm = self.trusted("npm")
        answer = (npm and self.ask([npm, "config", "get", "globalconfig"], self.new_case())) or ""
        if not answer.strip():
            found.doubt("the global npmrc, because npm did not say where it is")
        global_file = Path(answer.strip().splitlines()[-1]) if answer.strip() else Path("/nonexistent")
        named = {k.lower(): v for k, v in drill.environ.items() if v}
        given = named.get("npm_config_userconfig")
        config = drill.environ.get("XDG_CONFIG_HOME")
        usual = "Library/Preferences" if sys.platform == "darwin" else ".config"
        pnpm = (Path(config) if config else drill.home / usual) / "pnpm"
        # npm does not read pnpm's files. They are read only to say that a cooldown is in the wrong one.
        theirs = found if self.name == "pnpm" else Settings()

        def yaml(path: Path, place: str) -> str:
            return settings.pnpm_yaml(self.text(path, place), place, registry, theirs)

        def npmrc(path: Path, place: str, into: Settings = found) -> str:
            return settings.npmrc(self.text(path, place), place, registry, into)

        self.files = {}
        if (project / "pnpm-workspace.yaml").exists():
            text = yaml(project / "pnpm-workspace.yaml", "pnpm-workspace.yaml")
            self.files["project/pnpm-workspace.yaml"] = text
        source = self.text(project / "package.json", "package.json")
        self.base = settings.package_json(source, found, theirs) if source else {}
        self.files["project/.npmrc"] = npmrc(project / ".npmrc", "project .npmrc")
        if (pnpm / "config.yaml").exists():
            self.files["home/.config/pnpm/config.yaml"] = yaml(pnpm / "config.yaml", "pnpm config.yaml")
        for name in ("rc", "auth.ini"):  # up to version 10, and from version 11 on
            if (pnpm / name).exists():
                self.files[f"home/.config/pnpm/{name}"] = npmrc(pnpm / name, f"pnpm {name}", theirs)
        user = drill.home / ".npmrc"
        if given:
            user = drill.home / given[2:] if given.startswith("~/") else project / given
        # `npm run` names both files also if they do not exist, but then in their usual places.
        usual_global = Path(named.get("npm_config_global_prefix", "/nonexistent")) / "etc/npmrc"
        for key, file, normal in (
            ("userconfig", user, drill.home / ".npmrc"),
            ("globalconfig", global_file, usual_global),
        ):
            if f"npm_config_{key}" in named and not file.exists() and file != normal:
                found.doubt(f"{key}, which names a file that does not exist (environment)")
        self.files["home/.npmrc"] = npmrc(user, "user .npmrc")
        had = len(found.used)
        everywhere = npmrc(global_file, "global npmrc")
        self.files["home/global-npmrc"] = everywhere
        if self.name == "pnpm":
            for name in (*MANIFESTS[1:], *WORKSPACES[1:], *PNPMFILES):
                if (project / name).exists():
                    found.doubt(f"{name.lstrip('.')} (project)")
            for name in PNPMFILES[:2]:
                if (drill.home / name).exists():
                    found.doubt(f"{name.lstrip('.')} (home directory)")
            # Whether pnpm reads the next ones depends on its version.
            if "registry=" in re.sub(r"(?m)^@.*$", "", self.files.get("home/.config/pnpm/rc", "")):
                found.doubt("registry (pnpm rc)")
            node = shutil.which("node", path=drill.trusted_path or "/nonexistent")
            beside = Path(node).resolve().parents[1] / "etc/npmrc" if node else global_file
            if beside.exists() and beside.resolve() != global_file.resolve():
                found.doubt("another global npmrc, beside node")
            for name in ("COREPACK_ENABLE_PROJECT_SPEC", "COREPACK_ENABLE_STRICT", "COREPACK_ENV_FILE"):
                if name in drill.environ:
                    found.doubt(f"{name} (environment)")
            # Whether pnpm reads these two depends on its version.
            if len(found.used) > had:
                found.doubt("the settings in the global npmrc")
            if given and user.resolve() != (drill.home / ".npmrc").resolve():
                found.doubt("npm_config_userconfig (environment)")
        else:
            found.values += theirs.values
        self.look_up()
        # Without a registry of their own, these files get the one that stands for registry.npmjs.org.
        # The user's file is the only one that every version reads, so it repeats the global one.
        lines = [line for line in everywhere.splitlines() if line.startswith("registry=")]
        stand_in = "\n".join(lines or [f"registry={registry}/npm/"]) + "\n"
        self.files["home/global-npmrc"] = stand_in + everywhere
        self.files["home/.npmrc"] = stand_in + self.files["home/.npmrc"]
        plain = f"registry={registry}/npm/\n"
        self.open_files = {
            "project/.npmrc": plain + "dangerously-allow-all-scripts=true\n",
            "home/.npmrc": plain,
            "home/global-npmrc": plain,
            "project/pnpm-workspace.yaml": "packages: ['.']\nminimumReleaseAge: 0\n"
            "dangerouslyAllowAllBuilds: true\n",
        }

    def look_up(self) -> None:
        """Doubts the result if a directory above makes the package manager use other settings.

        npm and pnpm look for the root of a workspace. Without a package.json they use the next
        directory above that has one, or that has a node_modules. Without a packageManager of its own,
        the version of pnpm can come from a package.json above.
        """
        project = self.drill.project
        alone = (project / "package.json").exists() or (project / "node_modules").is_dir()
        for above, folder in enumerate(project.parents, 1):
            manifest = folder / "package.json"
            names = []
            text = manifest.read_bytes() if manifest.exists() else b""
            versioned = (
                self.name == "pnpm" and "packageManager" not in self.base and b"packageManager" in text
            )
            if self.name == "pnpm":
                names += [name for name in (*WORKSPACES, *MANIFESTS[1:]) if (folder / name).exists()]
            if text and (not alone or b"workspaces" in text or versioned):
                names.append("package.json")
            if not alone and (folder / "node_modules").is_dir():
                names.append("node_modules")
            for name in names:
                self.found.doubt(f"{name} ({above} above the project)")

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

    @property
    def unsupported(self) -> str:
        """pnpm 12 keeps a lock in /tmp, outside the drill, and looks itself up in the registry."""
        version = self.version or str(self.base.get("packageManager", "")).removeprefix("pnpm@")
        if self.started and not version:
            # pnpm 11 stops if it is not the version named here. pnpm 10 takes no notice.
            wanted = (self.base.get("devEngines") or {}).get("packageManager")
            for entry in wanted if isinstance(wanted, list) else [wanted]:
                if isinstance(entry, dict) and entry.get("name") == "pnpm":
                    version = str(entry.get("version", "")).lstrip("^~=v> ")
        major = re.match(r"\d+", version)
        if major and int(major[0]) >= 12 and "||" not in version:
            return f"pnpm {major[0]} is not supported yet; pnpm 9, 10 and 11 are"
        return ""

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
        # One value of a wrong type is enough for uv to ignore a whole [tool.uv] table, with a warning.
        uv = self.trusted("uv")
        answer = uv and self.ask([uv, "cache", "dir"], self.new_case(), project)
        if not answer or "ailed to parse" in answer:
            found.doubt("settings that uv itself could not read")
        stand_in = f'[[index]]\nurl = "{registry}/pypi/"\ndefault = true\n'
        self.open_files = {"home/system/uv/uv.toml": stand_in}
        only = drill.environ.get("UV_CONFIG_FILE")
        if only or settings.uv_switch(drill.environ.get("UV_NO_CONFIG", "")):
            # uv then ignores every other settings file, and so does the drill.
            self.files = dict(self.open_files)
            found.used.append(f"{'UV_CONFIG_FILE' if only else 'UV_NO_CONFIG'} (environment)")
            if only:
                table = settings.uv_file((project / only).read_text(), False)
                text = settings.uv_table(table, "UV_CONFIG_FILE", registry, found)
                self.files["home/.config/uv/uv.toml"] = text.replace("[[INDEX]]", "[[index]]")
            found.public_index = found.public_index or not found.default_index
            return
        for above, folder in enumerate(project.parents, 1):
            # A directory above can be the root of a workspace, or the first one that has settings.
            try:
                relevant = (folder / "pyproject.toml").exists() and settings.uv_file(
                    (folder / "pyproject.toml").read_text(), True
                )
            except ValueError:
                relevant = {"unreadable": True}
            for name, sign in (("uv.toml", (folder / "uv.toml").exists()), ("pyproject.toml", relevant)):
                if sign:
                    found.doubt(f"{name} ({above} above the project)")
        # uv uses uv.toml and ignores [tool.uv] if both exist.
        if (project / "uv.toml").exists():
            table = settings.uv_file(self.text(project / "uv.toml", "uv.toml"), False)
            text = settings.uv_table(table, "project uv.toml", registry, found)
            self.files["project/uv.toml"] = text.replace("[[INDEX]]", "[[index]]")
        elif (project / "pyproject.toml").exists():
            table = settings.uv_file(self.text(project / "pyproject.toml", "pyproject.toml"), True)
            text = settings.uv_table(table, "pyproject.toml", registry, found)
            self.pyproject_table = "[tool.uv]\n" + text.replace("[[INDEX]]", "[[tool.uv.index]]")
        user = settings.uv_file(self.text(config / "uv/uv.toml", "user uv.toml"), False)
        user_text = settings.uv_table(user, "user uv.toml", registry, found)
        system_file = Path("/etc/uv/uv.toml")
        for name in (drill.environ.get("XDG_CONFIG_DIRS") or "/etc/xdg").split(":"):
            if name and (Path(name) / "uv/uv.toml").exists():
                system_file = Path(name) / "uv/uv.toml"
                break
        system = settings.uv_file(self.text(system_file, "system uv.toml"), False)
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
        listed = self.configuration()
        requirements = self.text(self.drill.project / "requirements.txt", "requirements.txt")
        requirements = requirements.removeprefix("\ufeff")  # pip skips it as well
        self.env, self.options = settings.pip_settings(
            listed, requirements, self.drill.registry.url, self.found
        )

    def configuration(self) -> list[tuple[str, str, str]]:
        """What `pip config list` says, or for another pip the parts that do not belong to it.

        The project's own pip is not asked, because it could be any program.
        """
        found, pip = self.found, self.trusted("pip3", "pip")
        chosen = self.drill.environ.get("PIP_CONFIG_FILE")
        if pip == self.executable or chosen == os.devnull:
            parts, own = [""], ""
        else:
            parts = ["--global", "--user"]
            own = self.text(Path(self.executable).parent.parent / "pip.conf", "pip.conf of the environment")
        if chosen and chosen != os.devnull and (pip != self.executable or not Path(chosen).is_absolute()):
            found.doubt("PIP_CONFIG_FILE (environment)")
        entries = []
        for part in parts:
            # Without these two options pip prints warnings, and a line that is not a setting is a doubt.
            quiet = ["--no-cache-dir", "--disable-pip-version-check"]
            command = ["config", *filter(None, [part]), "list", *quiet]
            answer = pip and self.ask([pip, *command], self.new_case())
            if answer is None:
                found.drop("could not be read", "pip-configuration")
            entries += settings.pip_listed(answer or "", found)
        # In the order of their priority. Both answers contain the environment, which is above all.
        return [*entries, *settings.pip_file(own)]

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

    declared: set[str] = set()
    manifest = json.loads((project / "package.json").read_text()) if has("package.json") else {}
    declared.add(str(manifest.get("packageManager", "")).partition("@")[0])
    engines = manifest.get("devEngines")
    wanted = engines.get("packageManager") if isinstance(engines, dict) else None
    for entry in wanted if isinstance(wanted, list) else [wanted]:
        if isinstance(entry, dict):
            declared.add(str(entry.get("name", "")))
    tables = tomllib.loads((project / "pyproject.toml").read_text()) if has("pyproject.toml") else {}
    tools = tables.get("tool", {})
    others = {
        "yarn": has("yarn.lock", ".yarnrc.yml", ".yarnrc") or "yarn" in declared,
        "bun": has("bun.lock", "bun.lockb", "bunfig.toml") or "bun" in declared,
        "deno": has("deno.json", "deno.jsonc", "deno.lock"),
        "poetry": has("poetry.lock") or "poetry" in tools,
        "pdm": has("pdm.lock") or "pdm" in tools,
        "pipenv": has("Pipfile"),
        "cargo": has("Cargo.toml"),
        "go": has("go.mod"),
        "bundler": has("Gemfile"),
        "composer": has("composer.json"),
    }
    pnpm = has("pnpm-lock.yaml", *WORKSPACES, *MANIFESTS[1:]) or "pnpm" in manifest or "pnpm" in declared
    other_node = pnpm or others["yarn"] or others["bun"]
    signs = {
        "npm": has("package-lock.json", "npm-shrinkwrap.json")
        or "npm" in declared
        or (has("package.json", ".npmrc") and not other_node),
        "pnpm": pnpm,
        "uv": has("uv.lock", "uv.toml") or bool(tools.get("uv")),
        "pip": has("requirements.txt"),
    }
    found = [n for n, sign in signs.items() if sign], [n for n, sign in others.items() if sign]
    if not {"uv", "pip", "poetry", "pdm", "pipenv"} & {*found[0], *found[1]}:
        if (
            {"project", "build-system"} & tables.keys()
            or has("setup.py")
            or any(project.glob("requirements*.txt"))
        ):
            found[1].append("python")
    return found
