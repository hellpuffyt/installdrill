"""Runs a command in a pseudo-terminal and draws what it printed as PNG images.

    python tools/pictures.py NAME COLUMNS 'SHELL COMMAND'

Writes docs/images/NAME-dark.png and NAME-light.png at twice the normal size, or social.png. The
text is the program's output, unchanged. CHROMIUM names a Chromium or chrome-headless-shell program.
"""

import fcntl
import html
import os
import pty
import re
import struct
import subprocess
import sys
import tempfile
import termios
from pathlib import Path

IMAGES = Path("docs/images")
THEMES = {
    "dark": ("#0d1117", "#e6edf3", {"31;1": "#ff7b72", "32": "#7ee787", "33": "#e3b341"}),
    "light": ("#ffffff", "#1f2328", {"31;1": "#cf222e", "32": "#116329", "33": "#7d4e00"}),
}
FONT = "font-family: ui-monospace, Menlo, Consolas, monospace"


def capture(command: str, columns: int) -> str:
    process, terminal = pty.fork()
    if process == 0:
        os.execv("/bin/sh", ["sh", "-c", command])  # noqa: S606 - the command comes from the person
    fcntl.ioctl(terminal, termios.TIOCSWINSZ, struct.pack("HHHH", 50, columns, 0, 0))
    data = b""
    try:
        while chunk := os.read(terminal, 65536):
            data += chunk
    except OSError:  # Linux reports the end of the output this way
        pass
    os.waitpid(process, 0)
    return data.decode().replace("\r\n", "\n").rstrip("\n")


def markup(text: str, colors: dict[str, str]) -> str:
    text = html.escape(text)
    text = re.sub(r"\x1b\[0m", "</b>", text)
    return re.sub(r"\x1b\[([\d;]+)m", lambda code: f'<b style="color:{colors[code[1]]}">', text)


def shoot(page: str, target: Path, width: int, height: int, scale: int) -> None:
    with tempfile.TemporaryDirectory() as folder:
        source = Path(folder) / "page.html"
        source.write_text(f"<!doctype html><meta charset=utf-8>{page}")
        command = [
            os.environ["CHROMIUM"],
            "--headless",
            "--hide-scrollbars",
            f"--user-data-dir={folder}/user",
        ]
        command += [f"--screenshot={target.resolve()}", f"--window-size={width},{height}"]
        command += [f"--force-device-scale-factor={scale}", source.as_uri()]
        subprocess.run(command, check=True, capture_output=True, timeout=60)  # noqa: S603


def main() -> None:
    name, columns, command = sys.argv[1:]
    text = f"$ {command}\n{capture(command, int(columns))}"
    if name == "social":
        background, ink, colors = THEMES["dark"]
        page = (
            f"<body style='margin:0;padding:56px 64px;background:{background};color:{ink};"
            "font-family:-apple-system,Helvetica,Arial,sans-serif'>"
            "<div style='font-size:72px;font-weight:700'>installdrill</div>"
            "<div style='font-size:30px;margin:10px 0 30px;opacity:.85'>"
            "Harmless test packages, your own settings: what gets through?</div>"
            f"<pre style='font-size:21px;line-height:1.45;margin:0;{FONT}'>{markup(text, colors)}</pre>"
        )
        shoot(page, IMAGES / "social.png", 1280, 640, 1)
        return
    lines = text.count("\n") + 1
    for theme, (background, ink, colors) in THEMES.items():
        page = (
            f"<body style='margin:0;padding:16px 20px;background:{background};color:{ink}'>"
            f"<pre style='font-size:15px;line-height:21px;margin:0;{FONT}'>{markup(text, colors)}</pre>"
        )
        width = round(int(columns) * 9.04) + 40
        shoot(page, IMAGES / f"{name}-{theme}.png", width, lines * 21 + 32, 2)


if __name__ == "__main__":
    main()
