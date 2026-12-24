"""Runs a command so that the kernel, not good behaviour, keeps it on loopback.

macOS: `sandbox-exec` allows loopback traffic only, and writing only inside the drill's temporary
directory. Linux: the whole tool moves into a new network namespace that has only a loopback device;
files are not covered there. A drill cannot run without this wall.
"""

import os
import shutil
import signal
import socket
import struct
import subprocess
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path

SANDBOX = "/usr/bin/sandbox-exec"
INSIDE = "INSTALLDRILL_INSIDE_NAMESPACE"
TIMEOUT = 60.0


class WallError(Exception):
    """The wall could not be set up, so nothing may run."""


@dataclass(frozen=True)
class Finished:
    code: int | None  # None: stopped after the time limit
    output: str


def enter_namespace(arguments: list[str]) -> None:
    """On Linux, start Python again with these arguments inside a network namespace of our own."""
    if sys.platform != "linux":
        return
    if os.environ.pop(INSIDE, None) is None:
        # Not from the PATH, which may contain a directory of the project.
        unshare = shutil.which("unshare", path="/usr/bin:/bin:/usr/sbin:/sbin:/run/current-system/sw/bin")
        if not unshare:
            raise WallError("the program 'unshare' (util-linux) was not found")
        command = [unshare, "--user", "--map-root-user", "--net", sys.executable, *arguments]
        os.execve(unshare, command, {**os.environ, INSIDE: "1"})  # noqa: S606 - no shell wanted
    import fcntl

    set_flags, up_and_running = 0x8914, 0x41
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as control:
        fcntl.ioctl(control, set_flags, struct.pack("16sh22x", b"lo", up_and_running))


class Wall:
    def __init__(self, writable: Path, unreadable: list[Path]) -> None:
        self.writable = writable
        if sys.platform not in ("darwin", "linux"):
            raise WallError("only macOS and Linux have a wall that keeps a drill on loopback")
        rules = [
            "(version 1)",
            "(allow default)",
            "(deny network*)",
            '(allow network-bind (local ip "localhost:*"))',
            '(allow network-inbound (local ip "localhost:*"))',
            '(allow network-outbound (remote ip "localhost:*"))',
            "(deny file-write*)",
            f'(allow file-write* (subpath {_quote(writable)}) (subpath "/dev"))',
        ]
        # For asking a package manager where its settings are.
        self.reading_profile = "\n".join(rules)
        rules += [f"(deny file-read* (subpath {_quote(path)}))" for path in unreadable]
        self.profile = "\n".join(rules)
        self._prove()

    def _prove(self) -> None:
        """Try to get out. 192.0.2.1 is reserved for documentation and belongs to nobody."""
        connect = "import socket; socket.create_connection(('192.0.2.1', 443), 3)"
        result = self.run([sys.executable, "-I", "-c", connect], self.writable, {})
        refused = "PermissionError" if sys.platform == "darwin" else "Network is unreachable"
        if refused not in result.output:
            raise WallError(f"a test connection was not refused by the system: {result.output[-300:]}")
        if sys.platform != "darwin":
            return
        with tempfile.TemporaryDirectory(prefix="installdrill-outside-") as outside:
            target = Path(outside).resolve() / "file"
            self.run(["/usr/bin/touch", str(target)], self.writable, {})
            if target.exists():
                raise WallError("a test file was written outside the temporary directory")

    def run(self, command: list[str], cwd: Path, env: dict[str, str], reading: bool = False) -> Finished:
        profile = self.reading_profile if reading else self.profile
        prefix = [SANDBOX, "-p", profile] if sys.platform == "darwin" else []
        process = subprocess.Popen(  # noqa: S603 - the command is built by this tool
            [*prefix, *command],
            cwd=cwd,
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            start_new_session=True,
        )
        code: int | None
        try:
            output, _ = process.communicate(timeout=TIMEOUT)
            code = process.returncode
        except subprocess.TimeoutExpired:
            _stop_group(process)
            output, _ = process.communicate()
            code = None
        except BaseException:
            _stop_group(process)
            raise
        return Finished(code, output.decode(errors="replace"))


def _stop_group(process: subprocess.Popen[bytes]) -> None:
    try:
        os.killpg(process.pid, signal.SIGKILL)
    except ProcessLookupError:
        pass


def _quote(path: Path) -> str:
    return '"' + str(path).replace("\\", "\\\\").replace('"', '\\"') + '"'
