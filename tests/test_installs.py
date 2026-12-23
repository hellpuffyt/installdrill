"""Real installs with the package managers on this machine."""

import json

from conftest import World, need, need_pnpm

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
