"""No place from which a package manager reads settings is ignored: it is used, or it is a doubt."""

from pathlib import Path

import pytest
from conftest import World, need

from installdrill import cli
from installdrill.drill import Result

SOURCES = {
    "npm": [
        "project/.npmrc",
        "home/.npmrc",
        "PREFIX/etc/npmrc",
        "npm_config_userconfig",
        "npm_config_globalconfig",
        "npm_config_tag",
    ],
    "pnpm": [
        "project/.npmrc",
        "project/pnpm-workspace.yaml",
        "project/pnpm-workspace.yml",
        "project/pnpm-workspaces.yaml",
        "project/package.yaml",
        "project/package.json5",
        "project/.pnpmfile.cjs",
        "project/.pnpmfile.mjs",
        "pnpm-workspace.yaml",
        "pnpm-workspaces.yml",
        "package.json",
        "home/.npmrc",
        "home/.pnpmfile.cjs",
        "home/.config/pnpm/rc",
        "home/.config/pnpm/auth.ini",
        "home/.config/pnpm/config.yaml",
        "PREFIX/etc/npmrc",
        "COREPACK_ENABLE_PROJECT_SPEC",
        "npm_config_tag",
        "pnpm_config_tag",
    ],
    "uv": [
        "project/pyproject.toml",
        "project/uv.toml",
        "pyproject.toml",
        "uv.toml",
        "home/.config/uv/uv.toml",
        "XDG_CONFIG_DIRS/uv/uv.toml",
        "UV_CONFIG_FILE",
        "UV_OFFLINE",
    ],
    "pip": [
        "project/requirements.txt",
        "home/.config/pip/pip.conf",
        "home/.pip/pip.conf",
        "PIP_CONFIG_FILE",
        "PIP_NO_DEPS",
    ],
}


@pytest.mark.parametrize(("manager", "source"), [(m, s) for m, names in SOURCES.items() for s in names])
def test_no_settings_source_is_ignored(world: World, manager: str, source: str) -> None:
    """Every source in docs/SETTINGS_SOURCES.md. A setting that is not copied is planted in each."""
    need("pip3" if manager == "pip" else manager)
    root = world.home.parent
    world.monkeypatch.setenv("XDG_CONFIG_HOME", str(world.home / ".config"))
    if manager in ("npm", "pnpm"):
        need("npm")
        world.write({"project/package.json": "{}"})
    ini = {"npm": "tag=x\n", "pnpm": "tag=x\n", "pip": "[install]\nno-deps = 1\n"}.get(
        manager, "offline = true\n"
    )
    texts = {
        "yaml": "tag: x\n",
        ".yml": "tag: x\n",
        "json": '{"packageManager": "pnpm@10.33.0"}',
        ".txt": "--no-deps\n",
    }
    name, _, rest = source.partition("/")
    if name.isupper() or "_config_" in name:
        file = root / "elsewhere" / rest
        is_file = rest or name.endswith(("_FILE", "config"))
        world.monkeypatch.setenv(name, str(root / "elsewhere" if rest else file / "f") if is_file else "1")
        source = str(Path("elsewhere", rest or "f"))
    text = texts.get(source[-4:], ini)
    if source.endswith("pyproject.toml"):
        text = f"[tool.uv]\n{ini}"
    world.write({source: text})
    assert doubts(world, manager)


@pytest.mark.parametrize("manager", SOURCES)
def test_an_empty_project_gives_no_doubt(world: World, manager: str) -> None:
    need("npm" if manager == "pnpm" else "pip3" if manager == "pip" else manager)
    name = {"uv": "pyproject.toml", "pip": "requirements.txt"}.get(manager, "package.json")
    world.write({f"project/{name}": "{}" if name.endswith("json") else ""})
    assert doubts(world, manager) == []


@pytest.mark.parametrize(
    ("manager", "name", "value"),
    [
        ("npm", "npm_config_globalconfig", "./g"),
        ("npm", "NPM_CONFIG_USERCONFIG", "u"),
        ("npm", "npm_config_userconfig", "${HOME}/u"),
        ("npm", "npm_config_userconfig", "/nonexistent/u"),
        ("npm", "npm_config_globalconfig", "/nonexistent/g"),
        ("npm", "npm_config_prefix", "p"),
        ("npm", "PREFIX", "~/p"),
        ("npm", "DESTDIR", "d"),
        ("pnpm", "pnpm_config_userconfig", "/nonexistent/u"),
        ("pnpm", "XDG_CONFIG_HOME", "c"),
        ("uv", "XDG_CONFIG_HOME", "c"),
        ("uv", "XDG_CONFIG_DIRS", "/etc/xdg:c"),
        ("pip", "XDG_CONFIG_HOME", "c"),
    ],
)
def test_a_place_that_the_drill_may_not_find_is_a_doubt(
    world: World, manager: str, name: str, value: str
) -> None:
    need("npm" if manager == "pnpm" else "pip3" if manager == "pip" else manager)
    world.write(
        {f"project/{ {'uv': 'pyproject.toml', 'pip': 'requirements.txt'}.get(manager, '.npmrc') }": ""}
    )
    assert doubts(world, manager) == []
    world.monkeypatch.setenv(name, value)
    assert doubts(world, manager)


def test_a_colon_in_a_prefix_is_no_doubt(world: World) -> None:
    need("npm")
    world.write({"project/package.json": "{}"})
    world.monkeypatch.setenv("PREFIX", "/nonexistent/x:y")
    assert doubts(world, "npm") == []


def test_the_usual_places_are_no_doubt_if_npm_run_names_them(world: World) -> None:
    need("npm")
    world.write({"project/package.json": "{}"})
    world.monkeypatch.setenv("npm_config_userconfig", str(world.home / ".npmrc"))
    world.monkeypatch.setenv("npm_config_globalconfig", "/nonexistent/etc/npmrc")
    world.monkeypatch.setenv("npm_config_global_prefix", "/nonexistent")
    assert doubts(world, "npm") == []


def doubts(world: World, manager: str) -> list[str]:
    found: list[str] = []

    def run(judge: cli.Judge, check: str) -> Result:
        found.extend(judge.manager.found.doubts)
        return Result(check, "held", "")

    world.monkeypatch.setattr(cli.Judge, "run", run)
    world.drill(manager, checks=("fresh",))
    return found
