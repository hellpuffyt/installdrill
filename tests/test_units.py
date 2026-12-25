import json
import time
from datetime import UTC, datetime
from pathlib import Path

import pytest
from conftest import World

from installdrill import cli, settings
from installdrill.drill import Result, telling_line
from installdrill.managers import detect
from installdrill.settings import Settings

NOW = datetime(2026, 1, 31, tzinfo=UTC)


@pytest.mark.parametrize(
    ("manager", "key", "value", "days"),
    [
        ("npm", "min-release-age", "7", 7),
        ("npm", "before", "2026-01-01", 30),
        ("pnpm", "minimumReleaseAge", "1440", 1),
        ("uv", "exclude-newer", "7 days", 7),
        ("uv", "exclude-newer", "1 week", 7),
        ("uv", "exclude-newer", "PT24H", 1),
        ("uv", "exclude-newer", "2026-01-30T00:00:00Z", 1),
        ("pip", "uploaded-prior-to", "P3D", 3),
        ("npm", "min-release-age", "a week", None),
        ("uv", "exclude-newer", "P", None),
    ],
)
def test_window_units(manager: str, key: str, value: str, days: float | None) -> None:
    found = settings.window(manager, [("here", settings.plain(key), value)], NOW)
    assert found is not None
    assert found.days == (pytest.approx(days) if days is not None else None)


def test_own_setting_wins_over_one_of_another_manager() -> None:
    layers = [("a", "minreleaseage", "7"), ("b", "minimumreleaseage", "1440")]
    found = settings.window("pnpm", layers, NOW)
    assert found and found.native and found.days == 1
    found = settings.window("pnpm", layers[:1], NOW)
    assert found and not found.native and found.days == 7


def test_unknown_and_unsafe_settings_stay_out() -> None:
    found = Settings()
    text = "email=a@b.example\nsave-prefix=${HOME}\nignore-scripts=true\nnpm_token_without_equals\nregistry=https://x.example\n"
    copied = settings.npmrc(text, "here", "http://127.0.0.1:1", found)
    assert copied == "ignore-scripts=true\nregistry=http://127.0.0.1:1/npm-private/\n"
    assert "npm_token_without_equals" not in " ".join(found.left_out)
    assert "save-prefix (here, line 2)" in found.left_out
    assert "a credential (here, line 1)" in found.left_out
    assert "something that installdrill does not know (here, line 4)" in found.doubts


def test_a_hidden_name_is_reported_and_only_a_known_credential_is_harmless() -> None:
    found = Settings()
    text = "//npm.acme.example/:_authToken=x\n\n_password=x\nskip-key-check=true\ncafile=/x\n"
    settings.npmrc(text, "here", "http://127.0.0.1:1", found)
    hidden = "something that installdrill does not know (here, line 4)"
    assert found.left_out == [
        "a credential (here, line 1)",
        "a credential (here, line 3)",
        hidden,
        "cafile (here, line 5)",
    ]
    assert found.doubts == [hidden]


def test_yaml_blocks() -> None:
    found = Settings()
    text = (
        "packages:\n  - a/*\n# note\nminimumReleaseAge: 60 # an hour\nminimumReleaseAgeExclude:\n- one\n"
        'catalog:\n  x: 1\n"allowBuilds":\n  esbuild: true\npatchedDependencies:\n  y: z\n'
    )
    copied = settings.pnpm_yaml(text, "here", "http://127.0.0.1:1", found)
    assert "minimumReleaseAgeExclude:\n- one\n" in copied
    assert '"allowBuilds":\n  esbuild: true' in copied
    assert "catalog" not in copied and "patched" not in copied
    assert ("here", "minimumreleaseage", "60") in found.values


@pytest.mark.parametrize(
    ("text", "doubts"),
    [
        ("  minimumReleaseAge: 10080\n  allowBuilds:\n    x: true\n", 0),  # indented as a whole
        ("{minimumReleaseAge: 10080}\n", 1),
        ("minimumReleaseAge: 10080\n<<: *other\n", 1),
        ("registries: {default: https://x.example}\n", 1),
        ("registries:\n  default: ${URL}\n", 1),
        ("somethingNew: true\n", 1),
        ("catalog:\n  x: 1\nauditLevel: high\n", 0),
    ],
)
def test_unread_yaml_is_a_doubt(text: str, doubts: int) -> None:
    found = Settings()
    copied = settings.pnpm_yaml(text, "here", "http://127.0.0.1:1", found)
    assert len(found.doubts) == doubts
    if text.startswith(" "):
        assert copied == "minimumReleaseAge: 10080\nallowBuilds:\n  x: true\n"


def test_npmrc_syntax() -> None:
    found = Settings()
    text = (
        '"min-release-age" = "7"\nignore-scripts # note\nbefore=2026-01-01 ; https://x.example\n'
        "registry=https://npm.acme.example/ # ours\n@\x1b[2Jevil:registry=https://x.example/\n"
        "//x.example/:_authToken=abc\n[later]\nregistry=https://registry.npmjs.org/\nallow-git=none\n"
    )
    copied = settings.npmrc(text, "here", "http://127.0.0.1:1", found)
    assert copied == (
        'min-release-age="7"\nignore-scripts\nbefore=2026-01-01\nregistry=http://127.0.0.1:1/npm-private/\n'
    )
    assert found.npm_registry
    assert found.scopes == set()
    assert "\x1b" not in "".join(found.left_out)
    assert found.doubts == ["registry (here, line 5)"]
    assert "everything below a [section] line, which is ignored (here)" in found.left_out


def test_environment_settings_that_are_not_copied_are_named() -> None:
    found = Settings()
    npm = {"npm_config_user_agent": "x", "npm_config_tag": "next", "NPM_CONFIG_REGISTRY": "https://a.example"}
    copied = {"NPM_CONFIG_REGISTRY": "http://127.0.0.1:1/npm-private/"}
    assert settings.npm_environment("npm", npm, "http://127.0.0.1:1", found) == copied
    assert found.doubts == ["tag (environment)"]
    found = Settings("uv")
    uv = {"UV_NO_VERIFY_HASHES": "1", "UV_CACHE_DIR": "/x", "UV_INDEX_ACME_PASSWORD": "x"}
    assert settings.uv_environment(uv, found) == {}
    assert found.doubts == ["no-verify-hashes (environment)"]
    assert found.left_out[1:] == ["cache-dir (environment)", "a credential (environment)"]


def test_the_cooldown_is_shown_in_its_own_unit() -> None:
    def shown(manager: str, key: str, value: str) -> str:
        found = settings.window(manager, [("here", settings.plain(key), value)], NOW)
        assert found
        return found.written

    assert shown("npm", "min-release-age", "7") == "7 days"
    assert shown("pnpm", "minimumReleaseAge", "7") == "7 minutes"
    assert shown("pnpm", "minimumReleaseAge", "10080") == "10080 minutes (7 days)"
    assert shown("uv", "exclude-newer", "1 week") == "1 week"
    assert shown("npm", "before", "2026-01-01") == "30 days (2026-01-01)"


def test_pip_priority() -> None:
    listed = "global.only-binary='one'\ninstall.only-binary='two'\n:env:.pre='1'\nglobal.cert='/x'\n"
    found = Settings("pip")
    lines = "requests==1 \\\n    --hash=sha256:00\n--pre\n-r more.txt\n"
    env, options = settings.pip_settings(
        settings.pip_listed(listed, found), lines, "http://127.0.0.1:1", found
    )
    assert found.doubts == ["-r (requirements.txt, line 4)"]
    assert env["PIP_ONLY_BINARY"] == "two"
    assert env["PIP_INDEX_URL"] == "http://127.0.0.1:1/pypi/"
    assert options == ["--pre"]


def test_detection(tmp_path: Path) -> None:
    (tmp_path / "package.json").write_text(json.dumps({"packageManager": "yarn@4.1.0"}))
    (tmp_path / "bun.lock").touch()
    (tmp_path / "Cargo.toml").touch()
    (tmp_path / "pyproject.toml").write_text("[tool.poetry]\n")
    assert detect(tmp_path) == ([], ["yarn", "bun", "poetry", "cargo"])
    (tmp_path / "pyproject.toml").write_text('[project]\nname = "x"\n')
    assert detect(tmp_path) == ([], ["yarn", "bun", "cargo", "python"])
    (tmp_path / "pnpm-workspace.yaml").touch()
    (tmp_path / "uv.lock").touch()
    assert detect(tmp_path)[0] == ["pnpm", "uv"]


def test_text_fits_the_terminal_and_colors_only_the_verdict() -> None:
    check = {"check": "fresh", "verdict": "got through", "detail": "version 1.0.6 " * 6, "outside": []}
    entry = {
        "manager": "npm",
        "version": "1",
        "cooldown": None,
        "settings_copied": [],
        "settings_left_out": [],
    }
    report = {"managers": [{**entry, "checks": [check]}], "not_tested": []}
    plain = cli.as_text(report, 60)
    assert max(map(len, plain.splitlines())) <= 60
    assert "\x1b" not in plain
    colored = cli.as_text(report, 60, color=True)
    assert colored.count("\x1b[31;1mGOT THROUGH\x1b[0m") == 1
    assert colored.replace("\x1b[31;1m", "").replace("\x1b[0m", "") == plain


def test_the_quoted_error_has_no_path_and_no_local_address() -> None:
    output = 'warn: x\nerror: bad sum for "http://127.0.0.1:5/a.tgz". Wanted 1\n'
    assert telling_line(output, Path("/t"), Path("/h")) == "error: bad sum for a test package"
    assert (
        telling_line("ERR /t/case /h/.npmrc", Path("/t"), Path("/h"))
        == "ERR <temporary directory>/case ~/.npmrc"
    )


def test_unsupported_and_absent_managers_are_not_a_pass(world: World) -> None:
    world.write({"project/yarn.lock": "", "project/pnpm-lock.yaml": ""})
    world.monkeypatch.setenv("PATH", "/usr/bin:/bin")
    report = world.drill()
    assert report["exit_code"] == 2
    assert report["managers"] == []
    reasons = {entry["manager"]: entry["reason"] for entry in report["not_tested"]}
    assert reasons == {"yarn": "not supported", "pnpm": "not installed"}
    assert "yarn: NOT TESTED (not supported)" in cli.as_text(report)


def test_usage_errors(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(cli, "enter_namespace", lambda arguments: None)
    assert cli.main([str(tmp_path / "absent")]) == 2
    assert cli.main([str(tmp_path)]) == 2
    assert cli.main([str(tmp_path), "--scope", "@\x1b[2J"]) == 2
    assert "\x1b" not in (error := capsys.readouterr().err)
    assert "a scope looks like" in error
    assert cli.main([str(tmp_path)]) == 2
    assert "no package manager was recognised" in capsys.readouterr().err
    (tmp_path / "package.json").write_text("[]")
    assert cli.main([str(tmp_path)]) == 2
    assert "unexpected AttributeError" in capsys.readouterr().err


@pytest.mark.parametrize(
    "token", ["npm_" + "a1B2" * 9, "ghp_" + "a1B2" * 9, "planted", "pypi-planted", "x.y", "\x1b[2J"]
)
def test_a_pasted_credential_is_never_printed(token: str) -> None:
    """Wherever a name can stand. An unknown name is a doubt, and only its place is shown."""
    url = "http://127.0.0.1:1"
    found, theirs = Settings(), Settings()
    settings.npmrc(f"{token}=\n{token}\n{token} = x\n@{token}:registry=${{X}}\n", "a", url, found)
    settings.pnpm_yaml(f"{token}: x\nregistries:\n  {token}: https://x.example\n", "b", url, found)
    settings.package_json(json.dumps({"pnpm": {token: 1}}), found, theirs)
    settings.npm_environment("npm", {f"npm_config_{token}": "x"}, url, found)
    uv, pip = Settings("uv"), Settings("pip")
    settings.uv_table({token: 1, "index": [{"url": "https://x.example", token: 1}]}, "c", url, uv)
    settings.uv_environment({f"UV_{token}": "x"}, uv)
    settings.pip_settings([("install", token, "x")], f"--{token}\n-{token}\n-r {token}\n", url, pip)
    for one, doubts in ((found, 7), (theirs, 1), (uv, 3), (pip, 4)):
        assert token.lower() not in " ".join(one.left_out + one.used).lower()
        assert len(one.doubts) == doubts, one.doubts


@pytest.mark.parametrize(
    "line",
    [
        "-rbase.txt",
        "-cbase.txt",
        "${PIPFLAGS}",
        "requests ${PIPFLAGS}",
        "--no-\\\nbinary :all:",
        "--trusted-host x.example --no-binary :all:",
        "--pre --no-binary :all:",
        "-ihttps://pypi.acme.example/simple",
        "--no-bin :all:",
        "requests --no-binary :all:",
        "--no-binary ':all:",
        "# -*- coding: utf-16 -*-",
        "--find-links https://x.example",
    ],
)
def test_a_line_of_requirements_is_understood_or_a_doubt(line: str) -> None:
    found = Settings("pip")
    settings.pip_settings([], f"requests==1\n{line}\n", "http://127.0.0.1:1", found)
    copied = [value for _, key, value in found.values if key == "nobinary"]
    assert found.doubts or copied == [":all:"]


def test_requirements_that_are_no_doubt() -> None:
    found = Settings("pip")
    text = (
        "# --no-binary :all:\n\nrequests==1 \\\n  --hash=sha256:00 \\\n  --hash=sha256:01\n"
        "flask>=2 ; python_version > '3.8'  # note\nx @ https://x.example/x.whl\n./local\n"
        "-e .\n--prefer-binary\n--trusted-host=x.example\n--index-url https://pypi.org/simple\n"
    )
    _, options = settings.pip_settings([], text, "http://127.0.0.1:1", found)
    assert found.doubts == []
    assert options == ["--prefer-binary"]


def test_pip_output_that_is_not_understood_is_a_doubt() -> None:
    found = Settings("pip")
    text = "global.no-binary=':all:\\nx'\nWARNING: no\ninstall.pre=\"it's\"\n"
    entries = settings.pip_listed(text, found)
    assert entries == [("global", "no-binary", ":all:\nx"), ("install", "pre", "it's")]
    assert len(found.doubts) == 1
    found = Settings("pip")
    settings.pip_settings([*entries, ("install", "only-binary", ":all:")], "", "http://x", found)
    assert "the order decides" in found.doubts[0]


@pytest.mark.parametrize(
    ("files", "expected"),
    [
        ({"pyproject.toml": "[tool.poetry]\n", "package.json": "{}"}, (["npm"], ["poetry"])),
        ({"pyproject.toml": "[tool.pdm]\n", "package.json": "{}"}, (["npm"], ["pdm"])),
        ({"package.json": '{"devEngines": {"packageManager": {"name": "pnpm"}}}'}, (["pnpm"], [])),
        ({"package.json": '{"devEngines": {"packageManager": [{"name": "yarn"}]}}'}, ([], ["yarn"])),
        ({"package.json": '{"pnpm": {}}'}, (["pnpm"], [])),
    ],
)
def test_detection_by_declaration(
    tmp_path: Path, files: dict[str, str], expected: tuple[list[str], list[str]]
) -> None:
    for name, text in files.items():
        (tmp_path / name).write_text(text)
    assert detect(tmp_path) == expected


def test_a_named_check_that_does_not_apply_is_not_a_pass(world: World) -> None:
    world.write({"project/requirements.txt": ""})
    held = [Result("fresh", "held", ""), Result("runner", "not applicable", "")]
    world.monkeypatch.setattr(cli.Judge, "run", lambda judge, check: held[check == "runner"])
    world.monkeypatch.setattr(cli, "enter_namespace", lambda arguments: None)
    arguments = [str(world.project), "--manager", "pip"]
    assert cli.main([*arguments, "--check", "fresh"]) == 0
    assert cli.main([*arguments, "--check", "fresh", "--check", "runner"]) == 2


@pytest.mark.parametrize("mark", ["\x0b", "\x0c", "\x1c", "\x85", "\u2028", "\u2029"])
def test_a_comment_ends_only_where_the_package_managers_end_it(mark: str) -> None:
    """Python's splitlines() also ends a line at these characters."""
    found = Settings()
    settings.pnpm_yaml(f"# note{mark}ignoreScripts: true\n", "a", "http://x", found)
    settings.npmrc(f"# note{mark}ignore-scripts=true\n", "b", "http://x", found)
    assert found.values == []


@pytest.mark.parametrize("zone", ["Asia/Kathmandu", "America/New_York", "UTC"])
def test_a_date_without_a_time(monkeypatch: pytest.MonkeyPatch, zone: str) -> None:
    """As measured: npm starts the day in UTC, pip in local time, and uv includes the local day."""
    monkeypatch.setenv("TZ", zone)
    time.tzset()
    try:
        now = datetime(2026, 12, 24, 12).astimezone()
        ahead = now.utcoffset().total_seconds() / 86400  # type: ignore[union-attr]
        for manager, key, days in (
            ("npm", "before", 3.5 - ahead),
            ("pip", "uploadedpriorto", 3.5),
            ("uv", "excludenewer", 2.5),
        ):
            window = settings.window(manager, [("x", key, "2026-12-21")], now)
            assert window and window.days == pytest.approx(days)
    finally:
        monkeypatch.undo()
        time.tzset()


def test_the_last_of_the_same_setting_counts() -> None:
    found = Settings()
    settings.npmrc("min-release-age=30\nmin-release-age=1\n", "a", "http://x", found)
    window = settings.window("npm", found.values, datetime.now(UTC))
    assert window and window.days == 1


def test_a_scope_that_is_meant_to_be_public_is_not_a_lookalike() -> None:
    found = Settings()
    public, private = "https://registry.npmjs.org/", "https://npm.acme.example/"
    settings.npmrc(f"@types:registry={public}\n@acme:registry={private}\n", "a", "http://x", found)
    text = f"registries:\n  '@babel': {public}\n  '@other': {private}\n"
    settings.pnpm_yaml(text, "b", "http://x", found)
    assert found.scopes == {"@acme", "@other"}


def test_a_line_of_a_yaml_file_can_be_found() -> None:
    found = Settings()
    settings.pnpm_yaml("---\n# note\n\n  packages: []\n  zzz: 1\n  tag: x\n", "a", "http://x", found)
    assert found.doubts == ["something that installdrill does not know (a, line 5)", "tag (a, line 6)"]
