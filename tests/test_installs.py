"""Real installs with the package managers on this machine."""

import json
from pathlib import Path
from shlex import quote

import pytest
from conftest import World, need, need_pnpm

from installdrill import settings
from installdrill.managers import Manager

THROUGH, HELD, NONE = "got through", "held", "not applicable"
ALL = ("fresh", "transitive", "lockfile", "runner", "script", "tampered", "lookalike")


def row(*verdicts: str) -> dict[str, str]:
    return dict(zip(ALL, verdicts, strict=True))


def pnpm_project(world: World, version: str, workspace: str = "", npmrc: str = "") -> None:
    need_pnpm(version)
    world.write({"project/package.json": json.dumps({"name": "x", "packageManager": f"pnpm@{version}"})})
    if workspace:
        world.write({"project/pnpm-workspace.yaml": workspace})
    if npmrc:
        world.write({"project/.npmrc": npmrc})


def test_npm_without_settings(world: World) -> None:
    need("npm")
    world.write({"project/package.json": "{}"})
    assert world.verdicts("npm") == row(THROUGH, THROUGH, THROUGH, THROUGH, THROUGH, HELD, NONE)


def test_npm_with_settings(world: World) -> None:
    need("npm")
    npmrc = "min-release-age=7\nignore-scripts=true\n@acme:registry=https://npm.acme.example/\n"
    world.write({"project/package.json": "{}", "project/.npmrc": npmrc})
    assert world.verdicts("npm") == row(HELD, HELD, THROUGH, HELD, HELD, HELD, HELD)


def test_npm_user_settings_count_too(world: World) -> None:
    need("npm")
    world.write({"project/package.json": "{}", "home/.npmrc": "min-release-age=7\n"})
    assert world.verdicts("npm", checks=("fresh",)) == {"fresh": HELD}


def test_a_scope_without_its_own_registry_gets_the_public_package(world: World) -> None:
    need("npm")
    world.write({"project/package.json": "{}"})
    assert world.verdicts("npm", checks=("lookalike",), scopes=("@acme",)) == {"lookalike": THROUGH}


def test_pnpm_9_has_no_cooldown_and_runs_scripts(world: World) -> None:
    pnpm_project(world, "9.15.9")
    assert world.verdicts("pnpm") == row(THROUGH, THROUGH, THROUGH, THROUGH, THROUGH, HELD, NONE)


def test_pnpm_10(world: World) -> None:
    pnpm_project(world, "10.33.0", "packages:\n  - apps/*\nminimumReleaseAge: 10080\n")
    assert world.verdicts("pnpm") == row(HELD, HELD, THROUGH, THROUGH, HELD, HELD, NONE)


def test_pnpm_11(world: World) -> None:
    pnpm_project(world, "11.17.0", "minimumReleaseAge: 10080\n")
    assert world.verdicts("pnpm") == row(HELD, HELD, HELD, HELD, HELD, HELD, NONE)


def test_pnpm_11_does_not_read_the_setting_from_npmrc(world: World) -> None:
    """Its one-day default stops the hour-old version, so only a second age shows the problem."""
    pnpm_project(world, "11.17.0", npmrc="minimum-release-age=10080\n")
    fresh, lockfile = world.drill("pnpm", checks=("fresh", "lockfile"))["managers"][0]["checks"]
    assert fresh["verdict"] == lockfile["verdict"] == THROUGH
    assert "published 1.5 days ago" in fresh["detail"]
    assert "published 6.3 days ago" in lockfile["detail"]


def test_pnpm_registries_block(world: World) -> None:
    pnpm_project(world, "11.17.0", "registries:\n  '@acme': https://npm.acme.example/\n")
    assert world.verdicts("pnpm", checks=("lookalike",)) == {"lookalike": HELD}


def test_uv_without_settings(world: World) -> None:
    need("uv")
    world.write({"project/uv.toml": ""})
    assert world.verdicts("uv") == row(THROUGH, THROUGH, THROUGH, THROUGH, THROUGH, HELD, NONE)


def test_uv_project_settings_do_not_reach_uvx(world: World) -> None:
    need("uv")
    project = """
[project]
name = "x"
[tool.uv]
exclude-newer = "7 days"
no-build = true
[[tool.uv.index]]
url = "https://pypi.acme.example/simple"
"""
    world.write({"project/pyproject.toml": project})
    assert world.verdicts("uv") == row(HELD, HELD, THROUGH, THROUGH, HELD, HELD, HELD)


def test_uv_user_settings_reach_uvx(world: World) -> None:
    need("uv")
    world.write({"project/uv.toml": "", "home/.config/uv/uv.toml": 'exclude-newer = "7 days"\n'})
    assert world.verdicts("uv", checks=("fresh", "runner")) == {"fresh": HELD, "runner": HELD}


def test_uv_index_settings(world: World) -> None:
    need("uv")
    index = '[[index]]\nurl = "https://pypi.acme.example/simple"\n'
    world.write({"project/uv.toml": 'index-strategy = "unsafe-best-match"\n' + index})
    assert world.verdicts("uv", checks=("lookalike",)) == {"lookalike": THROUGH}
    world.write({"project/uv.toml": index + "default = true\n"})
    assert world.verdicts("uv", checks=("fresh", "lookalike")) == {"fresh": THROUGH, "lookalike": NONE}


def test_pip_without_settings(world: World) -> None:
    need("pip3")
    world.write({"project/requirements.txt": "--extra-index-url https://pypi.acme.example/simple\n"})
    assert world.verdicts("pip") == row(THROUGH, THROUGH, THROUGH, NONE, THROUGH, NONE, THROUGH)


def test_pip_with_settings(world: World) -> None:
    need("pip3")
    conf = "[install]\nuploaded-prior-to = P7D\nonly-binary = :all:\n"
    world.write({"project/requirements.txt": "", "home/.config/pip/pip.conf": conf})
    assert world.verdicts("pip") == row(HELD, HELD, HELD, NONE, HELD, NONE, NONE)


def test_a_setting_that_breaks_every_install_is_not_a_pass(world: World) -> None:
    """Nothing arrives, but that says nothing about protection."""
    need("uv")
    world.write({"project/uv.toml": 'required-version = "==0.0.1"\n'})
    checks = ("fresh", "lockfile", "script", "tampered")
    assert world.verdicts("uv", checks=checks) == dict.fromkeys(checks, "inconclusive")


UV_WEEK = 'exclude-newer = "7 days"\nno-build = true\n'


def test_npm_ignores_settings_below_a_section(world: World) -> None:
    need("npm")
    npmrc = "[install]\nmin-release-age=7\nignore-scripts=true\n"
    world.write({"project/package.json": "{}", "project/.npmrc": npmrc})
    assert world.verdicts("npm", checks=("fresh", "script")) == {"fresh": THROUGH, "script": THROUGH}


def test_npm_allows_a_comment_after_a_value(world: World) -> None:
    need("npm")
    world.write({"project/package.json": "{}", "project/.npmrc": "min-release-age=7 # days\n"})
    assert world.verdicts("npm", checks=("fresh",)) == {"fresh": HELD}


def test_a_scope_uses_the_private_default_registry(world: World) -> None:
    need("npm")
    world.write({"project/package.json": "{}", "project/.npmrc": "registry=https://npm.acme.example/\n"})
    assert world.verdicts("npm", checks=("lookalike",), scopes=("@acme",)) == {"lookalike": HELD}


def test_a_left_out_setting_that_may_weaken_a_check_is_not_a_pass(world: World) -> None:
    """The project turns off, through a variable, what the user turned on. npm then runs scripts."""
    need("npm")
    world.write(
        {
            "project/package.json": "{}",
            "project/.npmrc": "ignore-scripts=${SKIP}\n",
            "home/.npmrc": "ignore-scripts=true\nfund=false\n",
        }
    )
    report = world.drill("npm", checks=("script",))
    check = report["managers"][0]["checks"][0]
    assert (check["verdict"], report["exit_code"]) == ("inconclusive", 2)
    assert check["detail"].endswith("may change the result: ignore-scripts (project .npmrc, line 1)")


def test_minutes_that_were_meant_as_days(world: World) -> None:
    pnpm_project(world, "10.33.0", "minimumReleaseAge: 7\n")
    entry = world.drill("pnpm", checks=("fresh",))["managers"][0]
    assert entry["checks"][0]["verdict"] == THROUGH
    assert "published 1 hour ago" in entry["checks"][0]["detail"]
    assert entry["cooldown"]["written"] == "7 minutes"


def test_pnpm_trusts_the_lockfile_if_told_to(world: World) -> None:
    pnpm_project(world, "11.17.0", "minimumReleaseAge: 10080\ntrustLockfile: true\n")
    assert world.verdicts("pnpm", checks=("lockfile",)) == {"lockfile": THROUGH}


@pytest.mark.parametrize("place", ["project/uv.toml", "project/pyproject.toml"])
def test_uv_no_config_turns_the_settings_off(world: World, place: str) -> None:
    need("uv")
    world.write({place: UV_WEEK if place.endswith("uv.toml") else "[tool.uv]\n" + UV_WEEK})
    world.monkeypatch.setenv("UV_NO_CONFIG", "1")
    assert world.verdicts("uv", checks=("fresh", "script")) == {"fresh": THROUGH, "script": THROUGH}


def test_uv_config_file_replaces_the_other_files(world: World) -> None:
    need("uv")
    world.write({"project/uv.toml": UV_WEEK, "home/other.toml": "no-build = true\n"})
    world.monkeypatch.setenv("UV_CONFIG_FILE", str(world.home / "other.toml"))
    assert world.verdicts("uv", checks=("fresh", "script")) == {"fresh": THROUGH, "script": HELD}


def test_uv_cooldown_of_one_index(world: World) -> None:
    need("uv")
    index = '[[index]]\nurl = "https://pypi.org/simple"\ndefault = true\nexclude-newer = false\n'
    world.write({"project/uv.toml": UV_WEEK + index})
    assert world.verdicts("uv", checks=("fresh",)) == {"fresh": THROUGH}


def test_the_pip_of_the_project_is_used_but_never_reads_the_real_home(world: World) -> None:
    real = need("pip3")
    world.write(
        {
            "project/requirements.txt": "",
            "project/venv/bin/pip": f'#!/bin/sh\nexec {quote(real)} "$@"\n',
            "project/venv/pip.conf": "[global]\nuploaded-prior-to = P7D\n",
        }
    )
    (world.project / "venv/bin/pip").chmod(0o755)
    world.monkeypatch.setenv("PATH", f"{world.project}/venv/bin:{Path(real).parent}:/usr/bin:/bin")
    ask, asked, used = Manager.ask, [], []

    def watched(manager: Manager, command: list[str], *args, **extra):  # type: ignore[no-untyped-def]
        asked.append(command[0])
        used.append(manager.executable)
        return ask(manager, command, *args, **extra)

    world.monkeypatch.setattr(Manager, "ask", watched)
    assert world.verdicts("pip", checks=("fresh",)) == {"fresh": HELD}
    # Two questions, one for the global file and one for the user's.
    assert used == [str(world.project / "venv/bin/pip")] * 2
    assert asked == [real] * 2


@pytest.mark.parametrize("manager", ["npm", "uv"])
def test_undocumented_variables_of_npm_run_and_uv_run_change_nothing(world: World, manager: str) -> None:
    """The drill leaves them out as harmless. Here they are copied, and the settings still hold."""
    need(manager)
    world.write(
        {
            "project/package.json": "{}",
            "project/.npmrc": "min-release-age=7\nignore-scripts=true\n",
            "project/uv.toml": UV_WEEK,
        }
    )
    values = {
        "npm_config_npm_version": "11.17.0",
        "npm_config_local_prefix": str(world.project),
        "npm_config_global_prefix": str(world.home),
        "UV_RUN_RECURSION_DEPTH": "1",
    }
    for name, value in values.items():
        world.monkeypatch.setenv(name, value)
    table = "_NPM" if manager == "npm" else "_UV"
    extra = {settings.plain(key) for key in settings.SET_BY_RUNNERS[manager]}
    world.monkeypatch.setattr(settings, table, getattr(settings, table) | extra)
    entry = world.drill(manager, checks=("fresh", "script"))["managers"][0]
    copied = " ".join(entry["settings_copied"])
    assert all(key in copied for key in settings.SET_BY_RUNNERS[manager])
    assert [check["verdict"] for check in entry["checks"]] == [HELD, HELD]
