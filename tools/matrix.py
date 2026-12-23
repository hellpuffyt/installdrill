"""Runs the drill for a list of settings and prints the table of results in the README.

Uses an empty home directory, so settings of the person who runs it do not count.
"""

import json
import os
import platform
import sys
import tempfile
from pathlib import Path

from installdrill.cli import drill
from installdrill.drill import CHECKS

SEVEN = "minimumReleaseAge: 10080\n"
PACKAGE = "package.json"
CASES: list[tuple[str, str, str, dict[str, str]]] = [
    ("npm", "", "none", {PACKAGE: "{}"}),
    ("npm", "", "`.npmrc`: `min-release-age=7`", {PACKAGE: "{}", ".npmrc": "min-release-age=7\n"}),
    ("npm", "", "`.npmrc`: `ignore-scripts=true`", {PACKAGE: "{}", ".npmrc": "ignore-scripts=true\n"}),
    ("pnpm", "9.15.9", "none", {}),
    ("pnpm", "10.33.0", "none", {}),
    ("pnpm", "10.33.0", "`pnpm-workspace.yaml`: `minimumReleaseAge: 10080`", {"pnpm-workspace.yaml": SEVEN}),
    ("pnpm", "11.17.0", "none", {}),
    ("pnpm", "11.17.0", "`pnpm-workspace.yaml`: `minimumReleaseAge: 10080`", {"pnpm-workspace.yaml": SEVEN}),
    ("pnpm", "11.17.0", "`.npmrc`: `minimum-release-age=10080`", {".npmrc": "minimum-release-age=10080\n"}),
    ("uv", "", "none", {"uv.toml": ""}),
    ("uv", "", '`uv.toml`: `exclude-newer = "7 days"`', {"uv.toml": 'exclude-newer = "7 days"\n'}),
    ("uv", "", "`uv.toml`: `no-build = true`", {"uv.toml": "no-build = true\n"}),
    ("pip", "", "none", {}),
    ("pip", "", "`PIP_UPLOADED_PRIOR_TO=P7D`", {"env": "PIP_UPLOADED_PRIOR_TO=P7D"}),
    ("pip", "", "`PIP_ONLY_BINARY=:all:`", {"env": "PIP_ONLY_BINARY=:all:"}),
]
SHORT = {"got through": "**got through**", "held": "held", "not applicable": "n/a", "inconclusive": "?"}


def main() -> None:
    os.environ.setdefault("COREPACK_HOME", os.path.expanduser("~/.cache/node/corepack"))
    checks = [name for name in CHECKS if name != "lookalike"]
    print("| Manager | Settings | " + " | ".join(checks) + " |")
    print("|---" * (len(checks) + 2) + "|")
    for manager, version, title, files in CASES:
        with tempfile.TemporaryDirectory() as folder:
            home, project = Path(folder) / "home", Path(folder) / "project"
            home.mkdir()
            project.mkdir()
            os.environ["HOME"] = str(home)
            if version:
                text = json.dumps({"packageManager": f"{manager}@{version}"})
                (project / PACKAGE).write_text(text)
            name, _, value = files.get("env", "").partition("=")
            if name:
                os.environ[name] = value
            for path, text in files.items():
                if path != "env":
                    (project / path).write_text(text)
            entry = drill(project, [manager], checks, [])["managers"][0]
            os.environ.pop(name, None)
        cells = " | ".join(SHORT[check["verdict"]] for check in entry["checks"])
        print(f"| {manager} {entry['version']} | {title} | {cells} |", flush=True)
    system = f"macOS {platform.mac_ver()[0]}, {platform.machine()}"
    print(f"\n{system}, Python {platform.python_version()}.", file=sys.stderr)


if __name__ == "__main__":
    main()
