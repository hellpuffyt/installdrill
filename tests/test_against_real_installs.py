"""Compares the drill's answer with a real install in the same, unchanged project.

The real package manager gets the developer's files as they are. Only its registry address is
replaced, by the loopback registry, and it runs behind the same wall. Most cases come from
independent reviews: the drill said "held" and the real install let the package in.
"""

import json
import os
import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path
from shlex import quote

import pytest
from conftest import World, need, need_pnpm

from installdrill import canary, cli
from installdrill.registry import Registry, Tripwire
from installdrill.wall import Wall

GOOD = "min-release-age=7\nignore-scripts=true\n"
PIP_GOOD = {"home/.config/pip/pip.conf": "[install]\nuploaded-prior-to = P7D\nonly-binary = :all:\n"}
UV_GOOD = 'exclude-newer = "7 days"\nno-build = true\n'
PROJECT = '[project]\nname = "x"\nversion = "1.0.0"\nrequires-python = ">=3.8"\n'
MANIFEST = json.dumps({"name": "x", "version": "1.0.0"})
ROOT = json.dumps({"name": "root", "private": True, "workspaces": ["project"]})
SOURCE = "--no-binary :all:\n"
PNPM_OFF = "packages: ['project']\nminimumReleaseAge: 0\ndangerouslyAllowAllBuilds: true\n"


def pnpm(version: str) -> str:
    return json.dumps({"name": "x", "version": "1.0.0", "packageManager": f"pnpm@{version}"})


Case = tuple[str, dict[str, str], dict[str, str]]

# Name: package manager, files, environment. "@" stands for the directory that holds home and project.
GETS_THROUGH: dict[str, Case] = {
    "npm-userconfig": (
        "npm",
        {
            "project/package.json": MANIFEST,
            "project/.npmrc": "userconfig=./ci.npmrc\n",
            "home/.npmrc": GOOD,
        },
        {},
    ),
    "npm-globalconfig": (
        "npm",
        {"project/package.json": MANIFEST, "project/.npmrc": "globalconfig=./none\n", "home/global": GOOD},
        {"npm_config_globalconfig": "@/home/global"},
    ),
    "npm-prefix": (
        "npm",
        {
            "project/package.json": MANIFEST,
            "project/.npmrc": "prefix=/other\n",
            "home/.npmrc": "prefix=@/home/pre\n",
            "home/pre/etc/npmrc": GOOD,
        },
        {},
    ),
    "npm-workspace-member": (
        "npm",
        {"package.json": ROOT, "project/package.json": MANIFEST, "project/.npmrc": GOOD},
        {},
    ),
    "npm-no-manifest": ("npm", {"package.json": MANIFEST, "project/.npmrc": GOOD}, {}),
    "pnpm-10-userconfig": (
        "pnpm",
        {
            "project/package.json": pnpm("10.33.0"),
            "project/.npmrc": "userconfig=./ci.npmrc\n",
            "project/pnpm-workspace.yaml": "dangerouslyAllowAllBuilds: true\n",
            "home/.npmrc": "minimum-release-age=10080\nignore-scripts=true\n",
        },
        {},
    ),
    "pnpm-11-parent": (
        "pnpm",
        {"pnpm-workspace.yaml": PNPM_OFF, "project/package.json": pnpm("11.17.0")},
        {},
    ),
    "pip-attached-r": ("pip", {"project/requirements.txt": "-rbase.txt\n", "project/base.txt": SOURCE}, {}),
    "pip-variable": ("pip", {"project/requirements.txt": "${PIPFLAGS}\n"}, {"PIPFLAGS": "--no-binary :all:"}),
    "pip-continued": ("pip", {"project/requirements.txt": "--no-\\\nbinary :all:\n"}, {}),
    "pip-continued-comment": ("pip", {"project/requirements.txt": "# note \\\n--no-binary :all:\n"}, {}),
    "pip-utf-16": ("pip", {"project/requirements.txt": "utf-16:" + SOURCE}, {}),
    "pip-bom": ("pip", {"project/requirements.txt": "\ufeff" + SOURCE}, {}),
    "pip-two-options": (
        "pip",
        {"project/requirements.txt": "--trusted-host x.example --no-binary :all:\n"},
        {},
    ),
    "pip-abbreviated": ("pip", {"project/requirements.txt": "--no-bin :all:\n"}, {}),
    "uv-workspace-member": (
        "uv",
        {
            "pyproject.toml": PROJECT.replace('"x"', '"root"')
            + '[tool.uv.workspace]\nmembers = ["project"]\n',
            "project/pyproject.toml": PROJECT + "[tool.uv]\n" + UV_GOOD,
        },
        {},
    ),
    "uv-parent": (
        "uv",
        {
            "uv.toml": 'exclude-newer = "2099-01-01T00:00:00Z"\nno-build = false\n',
            "project/pyproject.toml": PROJECT,
            "home/.config/uv/uv.toml": UV_GOOD,
        },
        {},
    ),
}
# Cases next to those above in which the settings do hold, and the drill has to say so.
HOLDS: dict[str, Case] = {
    "npm": ("npm", {"project/package.json": MANIFEST, "project/.npmrc": GOOD}, {}),
    "npm-user-prefix": (
        "npm",
        {
            "project/package.json": MANIFEST,
            "home/.npmrc": "prefix=@/home/pre\n",
            "home/pre/etc/npmrc": GOOD,
        },
        {},
    ),
    "npm-unrelated-parent": (
        "npm",
        {
            "package.json": MANIFEST,
            ".npmrc": "min-release-age=0\nignore-scripts=false\n",
            "project/package.json": MANIFEST,
            "project/.npmrc": GOOD,
        },
        {},
    ),
    "pip": (
        "pip",
        {"project/requirements.txt": "# a comment\n\n--prefer-binary  # note\n"},
        {},
    ),
    "uv-unrelated-parent": (
        "uv",
        {"pyproject.toml": PROJECT, "project/pyproject.toml": PROJECT + "[tool.uv]\n" + UV_GOOD},
        {},
    ),
}


def prepare(world: World, case: Case) -> str:
    manager, files, environ = case
    if manager == "pnpm":
        need_pnpm(json.loads(files["project/package.json"])["packageManager"].partition("@")[2])
    need("pip3" if manager == "pip" else manager)
    root = str(world.home.parent)
    for name, text in files.items():
        if text.startswith("utf-16:"):
            (world.home.parent / name).write_bytes(text.removeprefix("utf-16:").encode("utf-16"))
        else:
            world.write({name: text.replace("@/", root + "/")})
    if manager == "pip":
        world.write(PIP_GOOD)
    for name, value in environ.items():
        world.monkeypatch.setenv(name, value.replace("@", root))
    return manager


def real_install(world: World, manager: str, pip: str = "pip3") -> bool:
    """Whether the hour-old package arrives, or code runs during the install."""
    root = world.home.parent
    markers = root / "markers"
    markers.mkdir()
    registry, tripwire = Registry(markers), Tripwire()
    registry.packages = canary.releases(datetime.now(UTC), 7.0)
    environ = dict(os.environ) | {
        "TMPDIR": str(markers),
        "XDG_CACHE_HOME": str(root / "cache"),
        "COREPACK_ENABLE_NETWORK": "0",
        "HTTPS_PROXY": tripwire.url,
        "HTTP_PROXY": tripwire.url,
        "NO_PROXY": "127.0.0.1",
        "npm_config_registry": f"{registry.url}/npm/",
        "pnpm_config_registry": f"{registry.url}/npm/",
        "UV_DEFAULT_INDEX": f"{registry.url}/pypi/",
        "UV_PYTHON": sys.executable,
        "UV_PYTHON_DOWNLOADS": "never",
        "PIP_INDEX_URL": f"{registry.url}/pypi/",
        "PIP_CACHE_DIR": str(root / "cache"),
    }
    command = {
        "npm": ["npm", "install"],
        "pnpm": ["pnpm", "add"],
        "uv": ["uv", "add"],
        "pip": [pip, "install", "--target", "site", "-r", "requirements.txt"],
    }[manager]
    wall = Wall(root, [])
    for package in (canary.FRESH, canary.SCRIPT):
        wall.run([*command, package], world.project, environ, reading=True)
    registry.shutdown()
    tripwire.shutdown()
    assert registry.requests, "the package manager did not use the loopback registry"
    assert not tripwire.hosts
    newest = registry.packages[canary.FRESH][-1].version
    arrived = {json.loads(p.read_text())["version"] for p in root.rglob(f"{canary.FRESH}/package.json")}
    arrived |= {
        p.name.split("-")[1].removesuffix(".dist") for p in root.rglob("installdrill_fresh-*.dist-info")
    }
    return newest in arrived or (markers / "script").exists()


@pytest.mark.parametrize("name", GETS_THROUGH)
def test_never_held_if_a_real_install_lets_it_in(world: World, name: str) -> None:
    manager = prepare(world, GETS_THROUGH[name])
    report = world.drill(manager, checks=("fresh", "script"))
    assert real_install(world, manager)
    assert report["exit_code"] in (1, 2), cli.as_text(report)


@pytest.mark.parametrize("name", HOLDS)
def test_held_if_a_real_install_holds(world: World, name: str) -> None:
    manager = prepare(world, HOLDS[name])
    report = world.drill(manager, checks=("fresh", "script"))
    assert not real_install(world, manager)
    assert report["exit_code"] == 0, cli.as_text(report)


def virtual_environment(folder: Path) -> str:
    """With the pip of the base Python, because copying pip takes long."""
    base = getattr(sys, "_base_executable", sys.executable)
    options = ["--without-pip", "--system-site-packages"]
    subprocess.run([base, "-m", "venv", *options, str(folder)], check=True)
    pip = folder / "bin/pip"
    pip.write_text(f'#!/bin/sh\nexec {quote(str(folder / "bin/python"))} -m pip "$@"\n')
    pip.chmod(0o755)
    (folder / "bin/pip3").symlink_to(pip)
    return str(pip)


def test_the_user_file_counts_beside_the_file_of_the_environment(world: World) -> None:
    pip = virtual_environment(world.project / ".venv")
    world.write(
        {
            "project/requirements.txt": "",
            "home/.config/pip/pip.conf": "[install]\nno-binary = :all:\n",
            "project/.venv/pip.conf": "[global]\nonly-binary = :all:\nuploaded-prior-to = P7D\n",
        }
    )
    report = world.drill("pip", checks=("fresh", "script"))
    assert real_install(world, "pip", pip)
    assert report["exit_code"] in (1, 2), cli.as_text(report)


def test_another_active_environment_does_not_count(world: World) -> None:
    pip = virtual_environment(world.project / ".venv")
    other = virtual_environment(world.home / "other")
    good = PIP_GOOD["home/.config/pip/pip.conf"]
    world.write({"project/requirements.txt": "", "home/other/pip.conf": good})
    world.monkeypatch.setenv("VIRTUAL_ENV", str(world.home / "other"))
    world.monkeypatch.setenv("PATH", f"{Path(other).parent}{os.pathsep}{os.environ['PATH']}")
    report = world.drill("pip", checks=("fresh", "script"))
    assert real_install(world, "pip", pip)
    assert report["exit_code"] == 1, cli.as_text(report)


def test_the_file_of_the_project_environment_counts(world: World) -> None:
    pip = virtual_environment(world.project / ".venv")
    world.write(
        {
            "project/requirements.txt": "",
            "project/.venv/pip.conf": PIP_GOOD["home/.config/pip/pip.conf"],
        }
    )
    report = world.drill("pip", checks=("fresh", "script"))
    assert not real_install(world, "pip", pip)
    assert report["exit_code"] == 0, cli.as_text(report)


@pytest.mark.parametrize(
    ("manager", "variable", "private"),
    [
        ("npm", "npm_config_registry", True),
        ("npm", "pnpm_config_registry", False),
        ("pnpm", "npm_config_registry", False),
        ("pnpm", "pnpm_config_registry", True),
    ],
)
def test_only_the_variable_that_counts_moves_the_registry(
    world: World, manager: str, variable: str, private: bool
) -> None:
    """Asks the real package manager, version 11 of both, which registry it would use."""
    need("npm")
    need_pnpm("11.17.0")
    address = "https://npm.acme.example/"
    world.write({"project/package.json": MANIFEST if manager == "npm" else pnpm("11.17.0")})
    world.monkeypatch.setenv(variable, address)
    report = world.drill(manager, checks=("lookalike",), scopes=("@acme",))
    asked = Wall(world.home.parent, []).run(
        [manager, "config", "get", "registry"],
        world.project,
        dict(os.environ) | {"COREPACK_ENABLE_NETWORK": "0"},
        reading=True,
    )
    assert (address.rstrip("/") in asked.output) == private, asked.output
    assert report["exit_code"] == (0 if private else 1), cli.as_text(report)
