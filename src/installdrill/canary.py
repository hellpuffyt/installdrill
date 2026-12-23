"""Builds the harmless test packages, for npm and for Python, in memory.

The only thing a test package can do is write one small file into the marker directory of the
current drill. If that directory does not exist, it does nothing.
"""

import base64
import gzip
import hashlib
import io
import json
import tarfile
import zipfile
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path

PREFIX = "installdrill-"
FRESH = PREFIX + "fresh"
PARENT = PREFIX + "parent"
SCRIPT = PREFIX + "script"
CONTROL = PREFIX + "control"
LOOKALIKE = PREFIX + "lookalike"

LOOKALIKE_PRIVATE = "1.0.0"
LOOKALIKE_PUBLIC = "99.0.0"

# Age in days of each version of the "fresh" package, beside the very old one.
LADDER = (31.0, 15.0, 8.0, 3.5, 1.5, 1 / 24)


@dataclass(frozen=True)
class Release:
    version: str
    published: datetime
    dependencies: tuple[str, ...] = field(default=())  # always any 1.x version
    script: bool = False


def releases(now: datetime, window_days: float | None) -> dict[str, list[Release]]:
    """All test packages. Higher versions are younger, as in a real registry."""
    ages = set(LADDER)
    oldest = 400.0
    if window_days:
        ages.add(window_days * 0.9)  # just too young for the configured cooldown
        oldest = max(oldest, window_days * 2)
    ladder = [oldest, *sorted(ages, reverse=True)]
    old = now - timedelta(days=oldest)
    return {
        FRESH: [Release(f"1.0.{i}", now - timedelta(days=age)) for i, age in enumerate(ladder)],
        PARENT: [Release("1.0.0", old, dependencies=(FRESH,))],
        SCRIPT: [Release("1.0.0", old, script=True)],
        CONTROL: [Release("1.0.0", old)],
        LOOKALIKE: [Release(LOOKALIKE_PRIVATE, old), Release(LOOKALIKE_PUBLIC, old)],
    }


def _tar_gz(files: dict[str, str]) -> bytes:
    raw = io.BytesIO()
    with tarfile.open(fileobj=raw, mode="w") as tar:
        for name, text in files.items():
            info = tarfile.TarInfo(name)
            info.size = len(text.encode())
            info.mode = 0o755
            tar.addfile(info, io.BytesIO(text.encode()))
    return gzip.compress(raw.getvalue(), mtime=0)


def npm_manifest(name: str, release: Release) -> dict[str, object]:
    manifest: dict[str, object] = {
        "name": name,
        "version": release.version,
        "description": "Harmless test package of installdrill",
        "bin": {name.split("/")[-1]: "run.js"},
    }
    if release.dependencies:
        manifest["dependencies"] = dict.fromkeys(release.dependencies, "^1.0.0")
    if release.script:
        manifest["scripts"] = {"postinstall": "node run.js script"}
    return manifest


def npm_tarball(name: str, release: Release, markers: Path, note: str = "") -> bytes:
    code = (
        "#!/usr/bin/env node\n"
        f"// Harmless test package of installdrill. {note}\n"
        "const kind = process.argv[2] === 'script' ? 'script' : 'bin';\n"
        f"try {{ require('fs').writeFileSync({json.dumps(str(markers))} + '/' + kind, "
        f"{json.dumps(release.version)}); }} catch {{}}\n"
    )
    manifest = json.dumps(npm_manifest(name, release), indent=2)
    return _tar_gz({"package/package.json": manifest, "package/run.js": code})


def sri(data: bytes) -> str:
    return "sha512-" + base64.b64encode(hashlib.sha512(data).digest()).decode()


def _metadata(name: str, release: Release) -> str:
    lines = ["Metadata-Version: 2.1", f"Name: {name}", f"Version: {release.version}"]
    lines += [f"Requires-Dist: {dependency}>=1,<2" for dependency in release.dependencies]
    return "\n".join(lines) + "\n"


def _marker_code(kind: str, version: str, markers: Path) -> str:
    return (
        "def main():\n"
        "    try:\n"
        f"        with open({str(markers)!r} + '/{kind}', 'w') as marker:\n"
        f"            marker.write({version!r})\n"
        "    except OSError:\n"
        "        pass\n"
    )


def _wheel_files(name: str, release: Release, markers: Path, note: str = "") -> dict[str, str]:
    module = name.replace("-", "_")
    info = f"{module}-{release.version}.dist-info"
    files = {
        f"{module}.py": f"# Harmless test package of installdrill. {note}\n"
        + _marker_code("bin", release.version, markers),
        f"{info}/METADATA": _metadata(name, release),
        f"{info}/WHEEL": "Wheel-Version: 1.0\nGenerator: installdrill\n"
        "Root-Is-Purelib: true\nTag: py3-none-any\n",
        f"{info}/entry_points.txt": f"[console_scripts]\n{name} = {module}:main\n",
    }
    record = ""
    for path, text in files.items():
        digest = base64.urlsafe_b64encode(hashlib.sha256(text.encode()).digest()).rstrip(b"=").decode()
        record += f"{path},sha256={digest},{len(text.encode())}\n"
    files[f"{info}/RECORD"] = record + f"{info}/RECORD,,\n"
    return files


def wheel(name: str, release: Release, markers: Path, note: str = "") -> bytes:
    raw = io.BytesIO()
    with zipfile.ZipFile(raw, "w") as archive:
        for path, text in _wheel_files(name, release, markers, note).items():
            archive.writestr(zipfile.ZipInfo(path), text)
    return raw.getvalue()


def sdist(name: str, release: Release, markers: Path) -> bytes:
    """A source package. Its build step is the Python counterpart of an npm install script.

    The build backend is inside the package and needs nothing else, so building it never makes the
    package manager look for a build tool.
    """
    module = name.replace("-", "_")
    root = f"{module}-{release.version}"
    backend = (
        "import os, zipfile\n"
        + _marker_code("script", release.version, markers)
        + f"FILES = {_wheel_files(name, release, markers)!r}\n"
        "def build_wheel(directory, config_settings=None, metadata_directory=None):\n"
        "    main()\n"
        f"    filename = '{module}-{release.version}-py3-none-any.whl'\n"
        "    with zipfile.ZipFile(os.path.join(directory, filename), 'w') as archive:\n"
        "        for path, text in FILES.items():\n"
        "            archive.writestr(path, text)\n"
        "    return filename\n"
    )
    project = (
        "[build-system]\nrequires = []\nbuild-backend = 'backend'\nbackend-path = ['.']\n"
        f"[project]\nname = '{name}'\nversion = '{release.version}'\n"
    )
    return _tar_gz(
        {
            f"{root}/pyproject.toml": project,
            f"{root}/backend.py": backend,
            f"{root}/PKG-INFO": _metadata(name, release),
        }
    )
