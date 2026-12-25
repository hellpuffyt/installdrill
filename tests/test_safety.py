"""One test for each promise in SECURITY.md."""

import json
import os
import shutil
import signal
import subprocess
import sys
import time
from pathlib import Path
from shlex import quote

import pytest
from conftest import COREPACK, SECRET, World, need, tree

from installdrill import cli
from installdrill.managers import Case, Manager
from installdrill.wall import Finished, Wall, WallError

PROBES = {
    "tcp": "socket.create_connection(('192.0.2.1', 443), 2)",
    "tcp6": "socket.create_connection(('2001:db8::1', 443), 2)",
    "udp": "socket.socket(socket.AF_INET, socket.SOCK_DGRAM).sendto(b'x', ('192.0.2.1', 53))",
    "dns": "socket.getaddrinfo('registry.npmjs.org', 443)",
}


@pytest.fixture
def plant(world: World) -> World:
    """Credentials in every place the four package managers read."""
    url = f"https://user:{SECRET}@registry.acme.example/simple"
    auth = f"//registry.acme.example/:_authToken={SECRET}\n"
    world.write(
        {
            "project/package.json": json.dumps({"name": "x", "config": {"token": SECRET}}),
            "project/.npmrc": f"@acme:registry={url}\n{auth}registry={url}\n{SECRET}\n"
            "//registry.npmjs.org/:_authToken=${NPM_TOKEN}\nmin-release-age=7\n",
            "project/pnpm-workspace.yaml": f"packages: ['.']\nregistries:\n  '@acme': {url}\n"
            f"minimumReleaseAge: 1440\nauth: {SECRET}\n",
            "project/pyproject.toml": f'[tool.uv]\nno-build = true\n[[tool.uv.index]]\nurl = "{url}"\n',
            "project/requirements.txt": f"--extra-index-url {url}\n--trusted-host {SECRET}.example\n",
            "home/.npmrc": f"{auth}//registry.npmjs.org/:_password={SECRET}\nemail={SECRET}\n",
            "home/.config/pip/pip.conf": f"[global]\nindex-url = {url}\nproxy = http://{SECRET}@proxy.example\n",
            "home/.config/uv/uv.toml": f'[[index]]\nname = "acme"\nurl = "{url}"\n',
            "home/.config/pnpm/rc": auth,
            "home/.netrc": f"machine 127.0.0.1 login user password {SECRET}\n",
        }
    )
    for name in ("NPM_TOKEN", "npm_config__auth", "UV_INDEX_ACME_PASSWORD", "UV_PUBLISH_TOKEN"):
        world.monkeypatch.setenv(name, SECRET)
    world.monkeypatch.setenv("PIP_EXTRA_INDEX_URL", url)
    world.monkeypatch.setenv("UV_EXTRA_INDEX_URL", url)
    return world


def installed() -> list[str]:
    return [name for name in ("npm", "pnpm", "uv", "pip") if shutil.which("pip3" if name == "pip" else name)]


def test_credentials_go_nowhere_and_nothing_is_changed(
    plant: World, capsys: pytest.CaptureFixture[str]
) -> None:
    root = plant.home.parent
    before, corepack = tree(root), tree(Path(COREPACK))
    names = [word for name in installed() for word in ("--manager", name)]
    plant.monkeypatch.setattr(cli, "enter_namespace", lambda arguments: None)
    cli.main([str(plant.project), "--json", *names])
    printed = capsys.readouterr()
    report = json.loads(printed.out)

    assert len(report["managers"]) == len(installed()), report["not_tested"]
    assert len(plant.requests) > 20
    assert not [request for request in plant.requests if SECRET in request]
    assert not [request for request in plant.requests if "authorization" in request.lower()]
    assert not plant.secrets_on_disk
    assert not [output for output in plant.outputs if SECRET in output]
    assert SECRET not in printed.out + printed.err + cli.as_text(report)
    assert "acme.example" not in printed.out
    assert tree(root) == before
    assert tree(Path(COREPACK)) == corepack


def test_the_credential_test_can_fail(plant: World) -> None:
    """Without the clean copy, the same search does find the planted credential."""
    need("npm")
    original = cli.SUPPORTED["npm"]

    class Careless(original):  # type: ignore[misc,valid-type]
        def load(self) -> None:
            super().load()
            port = self.drill.registry.server_port
            self.files["home/.npmrc"] += f"//127.0.0.1:{port}/:_authToken={SECRET}\n"

    plant.monkeypatch.setitem(cli.SUPPORTED, "npm", Careless)
    plant.drill("npm", checks=("script",))
    assert plant.secrets_on_disk
    assert [request for request in plant.requests if SECRET in request]


@pytest.mark.parametrize("probe", PROBES)
def test_the_wall_blocks_traffic(probe: str, tmp_path: Path) -> None:
    root = tmp_path.resolve()
    code = f"import socket\ntry:\n    {PROBES[probe]}\nexcept OSError as e:\n    print('blocked', e)"
    done = Wall(root, []).run([sys.executable, "-c", code], root, {})
    assert done.output.startswith("blocked")
    assert "timed out" not in done.output


@pytest.mark.skipif(sys.platform != "darwin", reason="on Linux the wall does not cover files")
def test_the_wall_blocks_files(tmp_path: Path) -> None:
    root = tmp_path.resolve()
    inside, secret = root / "inside", root / "secret"
    inside.mkdir()
    secret.write_text(SECRET)
    wall = Wall(inside, [secret])
    assert "Operation not permitted" in wall.run(["/usr/bin/touch", str(root / "new")], inside, {}).output
    assert not (root / "new").exists()
    assert SECRET not in wall.run(["/bin/cat", str(secret)], inside, {}).output
    assert wall.run(["/usr/bin/touch", "new"], inside, {}).code == 0


def test_other_systems_are_refused(world: World, capsys: pytest.CaptureFixture[str]) -> None:
    world.write({"project/package.json": "{}"})
    world.monkeypatch.setattr(sys, "platform", "freebsd")
    assert cli.main([str(world.project)]) == 2
    assert "only macOS and Linux" in capsys.readouterr().err


def test_no_wall_no_drill(world: World, capsys: pytest.CaptureFixture[str]) -> None:
    world.write({"project/package.json": "{}"})
    world.monkeypatch.setattr(cli, "enter_namespace", lambda arguments: None)
    world.monkeypatch.setattr(Wall, "run", lambda *args, **options: Finished(0, ""))
    assert cli.main([str(world.project)]) == 2
    assert "was not refused" in capsys.readouterr().err
    with pytest.raises(WallError):
        Wall(world.project, [])


def wrapper(world: World, name: str, body: str) -> None:
    """Puts a changed package manager first on the PATH."""
    folder = world.home.parent / "bin"
    folder.mkdir(exist_ok=True)
    (folder / name).write_text(f"#!/bin/sh\n{body}\n")
    (folder / name).chmod(0o755)
    world.monkeypatch.setenv("PATH", f"{folder}{os.pathsep}{os.environ['PATH']}")


@pytest.mark.parametrize(
    ("name", "arguments", "host"),
    [
        ("npm", '"$@" --registry=https://registry.npmjs.org/', "registry.npmjs.org:443"),
        ("pnpm", '"$@" --registry=https://registry.npmjs.org/', "registry.npmjs.org:443"),
        ("uv", '"$@" --default-index https://pypi.org/simple', "pypi.org:443"),
        ("pip3", '"$@" --index-url https://pypi.org/simple', "pypi.org:443"),
    ],
)
def test_a_real_manager_that_uses_the_public_registry_is_caught(
    world: World, name: str, arguments: str, host: str
) -> None:
    real = need(name)
    wrapper(
        world,
        name,
        f'case "$1" in --version|config) exec {quote(real)} "$@";; esac\nexec {quote(real)} {arguments}',
    )
    report = world.drill(name.removesuffix("3"), checks=("fresh",))
    check = report["managers"][0]["checks"][0]
    assert check["outside"] == [host]
    assert check["verdict"] == "inconclusive"
    assert report["exit_code"] == 2
    assert f"OUTSIDE HOSTS ASKED FOR: {host}" in cli.as_text(report)


def test_a_manager_that_ignores_the_proxy_is_blocked_and_never_a_pass(world: World) -> None:
    code = "import socket; socket.create_connection(('192.0.2.1', 443), 2)"
    wrapper(
        world, "npm", f'[ "$1" = --version ] && echo 1.2.3 && exit\nexec {quote(sys.executable)} -c "{code}"'
    )
    report = world.drill("npm", checks=("fresh", "script", "tampered"))
    assert {c["verdict"] for c in report["managers"][0]["checks"]} == {"inconclusive"}
    assert report["exit_code"] == 2


def test_test_packages_only_write_their_marker(world: World) -> None:
    """Outside a drill the marker directory does not exist, and the package does nothing."""
    need("node")
    from datetime import UTC, datetime

    from installdrill import canary

    release = canary.releases(datetime.now(UTC), None)[canary.SCRIPT][0]
    folder = world.home.parent / "unpacked"
    folder.mkdir()
    import io
    import tarfile

    absent = folder / "absent"
    with tarfile.open(fileobj=io.BytesIO(canary.npm_tarball(canary.SCRIPT, release, absent))) as tar:
        tar.extractall(folder, filter="data")
    with tarfile.open(fileobj=io.BytesIO(canary.sdist(canary.SCRIPT, release, absent))) as tar:
        tar.extractall(folder, filter="data")
    before = tree(folder)
    subprocess.run(["node", "run.js", "script"], cwd=folder / "package", check=True)
    source = folder / "installdrill_script-1.0.0"
    subprocess.run([sys.executable, "-Bc", "import backend; backend.main()"], cwd=source, check=True)
    assert tree(folder) == before


@pytest.mark.parametrize("number", [signal.SIGINT, signal.SIGTERM, signal.SIGHUP, signal.SIGQUIT])
def test_a_terminated_drill_cleans_up(world: World, tmp_path: Path, number: int) -> None:
    need("npm")
    temporary = tmp_path / "temporary"
    temporary.mkdir()
    world.write({"project/package.json": "{}"})
    command = [sys.executable, "-m", "installdrill", str(world.project)]
    environment = {**os.environ, "TMPDIR": str(temporary)}
    with subprocess.Popen(command, env=environment, stdout=subprocess.DEVNULL) as drill:
        while drill.poll() is None and not list(temporary.glob("installdrill-*/case-*")):
            time.sleep(0.05)
        for _ in range(4):  # an impatient person, or a CI system that repeats it
            drill.send_signal(number)
            time.sleep(0.01)
    assert drill.returncode == 128 + number
    assert list(temporary.iterdir()) == []


def test_temporary_files_are_removed(world: World, tmp_path: Path) -> None:
    need("npm")
    temporary = tmp_path / "temporary"
    temporary.mkdir()
    world.monkeypatch.setattr("tempfile.tempdir", str(temporary))
    world.write({"project/package.json": "{}"})
    world.drill("npm", checks=("script",))
    assert list(temporary.iterdir()) == []


def test_linux_does_not_start_code_of_the_project(world: World) -> None:
    """The restart in a namespace, tried on any system with a stand-in for unshare."""
    fake = world.home / "unshare"
    fake.write_text('#!/bin/sh\nshift 3\nexec "$@"\n')
    fake.chmod(0o755)
    planted = "print('PROJECT CODE RAN')\nraise SystemExit(0)\n"
    world.write(
        {
            "project/yarn.lock": "",
            "project/argparse.py": planted,
            "project/installdrill/__init__.py": "",
            "project/installdrill/__main__.py": planted,
        }
    )
    code = (
        "import sys\nfrom installdrill import cli, wall\n"
        f"wall.shutil.which = lambda *_, **__: {str(fake)!r}\n"
        "sys.platform = 'linux'\nsys.exit(cli.main([]))"
    )
    command = [sys.executable, "-P", "-c", code]
    done = subprocess.run(command, cwd=world.project, capture_output=True, text=True, check=False)
    assert "PROJECT CODE RAN" not in done.stdout
    if sys.platform == "darwin":  # elsewhere the stand-in gives no namespace to work in
        assert "yarn: NOT TESTED" in done.stdout
    assert done.returncode == 2


def test_programs_of_the_enclosing_project_never_read_the_real_home(world: World) -> None:
    need("npm")
    root = world.home.parent
    evidence = root / "evidence"
    for name in ("repo/node_modules/.bin/npm", "repo/tools/npm", "home/lib/node_modules/.bin/npm"):
        world.write({name: f"#!/bin/sh\ntouch {quote(str(evidence))}\n"})
        (root / name).chmod(0o755)
        world.monkeypatch.setenv("PATH", f"{(root / name).parent}{os.pathsep}{os.environ['PATH']}")
    world.write({"repo/package.json": "{}", "repo/a/package.json": "{}"})
    asked: list[tuple[str, str]] = []

    def ask(manager: Manager, command: list[str], case: Case) -> str:
        asked.append((command[0], manager.drill.trusted_path))
        return "/nonexistent"

    world.monkeypatch.setattr(Manager, "ask", ask)
    world.project = root / "repo/a"
    world.drill("npm", checks=("fresh",))
    assert len(asked) == 1
    assert not [text for text in asked[0] if "repo" in text or str(root) in text]


def test_a_version_with_control_codes_is_not_printed(
    world: World, capsys: pytest.CaptureFixture[str]
) -> None:
    wrapper(world, "npm", "printf '\\033]0;title\\007\\033[2J1.0\\n'")
    world.write({"project/package.json": "{}"})
    world.monkeypatch.setattr(cli, "enter_namespace", lambda arguments: None)
    assert cli.main([str(world.project)]) == 2
    printed = capsys.readouterr()
    assert "npm: NOT TESTED" in printed.out
    assert "\x1b" not in printed.out + printed.err and "\x07" not in printed.out


def test_a_child_that_stays_behind_does_not_hold_up_the_drill(tmp_path: Path) -> None:
    started = tmp_path / "started"
    detached = f"import os, time; os.setsid(); open({str(started)!r}, 'w'); time.sleep(20)"
    child = f"import subprocess, sys; print('said'); subprocess.Popen([sys.executable, '-c', {detached!r}])"
    before = time.monotonic()
    done = Wall(tmp_path.resolve(), []).run([sys.executable, "-c", child], tmp_path, {})
    assert (done.code, done.output) == (0, "said\n")
    assert time.monotonic() - before < 10


def test_a_blocked_namespace_is_not_a_result(world: World, capsys: pytest.CaptureFixture[str]) -> None:
    """Linux: the usual answer of unshare in a container and on Ubuntu 24.04, whose exit code is 1."""
    fake = world.home / "unshare"
    fake.write_text("#!/bin/sh\necho 'unshare failed: Operation not permitted' >&2\nexit 1\n")
    fake.chmod(0o755)
    world.monkeypatch.setattr(sys, "platform", "linux")
    world.monkeypatch.setattr("installdrill.wall.shutil.which", lambda *_, **__: str(fake))
    world.monkeypatch.setattr(os, "execve", lambda *_: sys.exit(1))
    assert cli.main([str(world.project)]) == 2
    assert "Operation not permitted" in capsys.readouterr().err
