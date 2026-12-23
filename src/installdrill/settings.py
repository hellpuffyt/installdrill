"""Reads a developer's package-manager settings and makes a copy that is safe to use in a drill.

Only settings named in the lists below are copied. Everything else stays out, so a credential in a
place this tool has never heard of stays out too. Every registry address is replaced by an address of
the loopback registry. Files are only read, never written.
"""

import json
import re
import tomllib
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from typing import Any
from urllib.parse import urlsplit

NPM_KEYS = """
    min-release-age min-release-age-exclude before minimum-release-age minimum-release-age-exclude
    minimum-release-age-strict minimum-release-age-ignore-missing-time reference-time trust-policy
    trust-policy-exclude trust-policy-ignore-after
    ignore-scripts ignore-dep-scripts allow-scripts strict-allow-scripts
    dangerously-allow-all-scripts allow-builds strict-dep-builds dangerously-allow-all-builds
    only-built-dependencies never-built-dependencies ignored-built-dependencies permissions
    side-effects-cache verify-deps-before-run
    allow-git allow-remote allow-file allow-directory block-exotic-subdeps
    package-lock prefer-frozen-lockfile frozen-lockfile verify-store-integrity
    save-exact save-prefix resolution-mode registry-supports-time-field
    replace-registry-host node-linker hoist shamefully-hoist pm-on-fail
    manage-package-manager-versions
""".split()
UV_KEYS = """
    exclude-newer exclude-newer-package no-build no-build-package no-binary no-binary-package
    index-strategy prerelease resolution required-version
""".split()
PIP_KEYS = "uploaded-prior-to only-binary no-binary pre all-releases only-final prefer-binary".split()
PUBLIC_HOSTS = {"pypi.org", "pypi.python.org", "registry.npmjs.org", "registry.yarnpkg.com"}


def plain(key: str) -> str:
    """minimumReleaseAge, minimum-release-age and MINIMUM_RELEASE_AGE are one setting."""
    return key.lower().replace("-", "").replace("_", "").removesuffix("[]")


_NPM = {plain(k) for k in NPM_KEYS}
_UV = {plain(k) for k in UV_KEYS}
_PIP = {plain(k) for k in PIP_KEYS}


@dataclass
class Settings:
    """What was found, for one package manager."""

    used: list[str] = field(default_factory=list)
    left_out: list[str] = field(default_factory=list)
    values: list[tuple[str, str, Any]] = field(default_factory=list)  # place, plain key, value
    scopes: set[str] = field(default_factory=set)
    public_index: bool = False
    private_index: bool = False
    default_index: bool = False  # uv: something replaces pypi.org

    def keep(self, place: str, key: str, value: Any) -> None:
        self.used.append(f"{key} ({place})")
        self.values.append((place, plain(key), value))

    def drop(self, place: str, key: str) -> None:
        """Only the name is noted. Names that contain a server address are not shown either."""
        odd = not re.fullmatch(r"-{0,2}[A-Za-z][\w.-]{0,40}", key)
        if odd or re.search(r"auth|passw|token|user|secret|cert|key", key, re.I):
            key = "a credential or an unreadable line"
        note = f"{key} ({place})"
        if note not in self.left_out:
            self.left_out.append(note)


def unsafe(text: str) -> bool:
    """Values that hold an address or refer to an environment variable are not copied."""
    return "://" in text or "${" in text


# npm and pnpm ------------------------------------------------------------------------------------


def npmrc(text: str, place: str, registry: str, found: Settings) -> str:
    lines = []
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line[0] in "#;":
            continue
        key, equals, value = (part.strip() for part in line.partition("="))
        if key.startswith("@") and key.endswith(":registry"):
            scope = key.partition(":")[0]
            lines.append(f"{key}={_npm_root(value, registry)}")
            found.scopes.add(scope)
            found.used.append(f"registry of one scope ({place})")
        elif key == "registry":
            found.used.append(f"registry ({place})")
        elif plain(key) in _NPM and not unsafe(value):
            lines.append(line)
            found.keep(place, key.removesuffix("[]"), value.strip("\"'") or "true")
        else:
            found.drop(place, key if equals else "")
    return "\n".join([*lines, f"registry={registry}/npm/", ""])


def _npm_root(url: str, registry: str) -> str:
    public = urlsplit(url.strip("\"'")).hostname in PUBLIC_HOSTS
    return f"{registry}/{'npm' if public else 'npm-private'}/"


def pnpm_yaml(text: str, place: str, registry: str, found: Settings) -> str:
    """Copies whole top-level blocks of a pnpm YAML file.

    shortcut: splits blocks at lines that start in column 0; a file written in flow style on one
    line is refused by pnpm or ends as inconclusive. Use a YAML parser if that turns out to matter.
    """
    blocks: list[tuple[str, list[str]]] = []
    for line in text.splitlines():
        if not line.strip() or line.lstrip().startswith("#") or line.strip() in ("---", "..."):
            continue
        top = re.match(r"""["']?([A-Za-z][\w.-]*)["']?\s*:(?:\s|$)""", line)
        if top:
            blocks.append((top[1], [line]))
        elif blocks:
            blocks[-1][1].append(line)
    out: list[str] = []
    for key, lines in blocks:
        block = "\n".join(lines)
        if key == "packages":
            out.append("packages: ['.']")
        elif key == "registries":
            out.append("registries:")
            out.append(f"  default: {registry}/npm/")
            for scope, url in re.findall(r"""^\s+["']?(@[\w.-]+)["']?\s*:\s*(\S+)""", block, re.M):
                out.append(f"  '{scope}': {_npm_root(url, registry)}")
                found.scopes.add(scope)
            found.used.append(f"registries ({place})")
        elif plain(key) in _NPM and not unsafe(block):
            out.append(block)
            value = lines[0].partition(":")[2].partition(" #")[0].strip().strip("\"'")
            found.keep(place, key, value)
        else:
            found.drop(place, key)
    return "\n".join([*out, ""])


def package_json(text: str, found: Settings) -> dict[str, Any]:
    place = "package.json"
    source = json.loads(text)
    kept: dict[str, Any] = {}
    for key in ("allowScripts", "packageManager", "devEngines"):
        if key in source and not unsafe(json.dumps(source[key])):
            kept[key] = source[key]
            found.keep(place, key, source[key])
    pnpm = source.get("pnpm")
    if isinstance(pnpm, dict):
        kept["pnpm"] = {}
        for key, value in pnpm.items():
            if plain(key) in _NPM and not unsafe(json.dumps(value)):
                kept["pnpm"][key] = value
                found.keep(place, key, value)
            else:
                found.drop(place, f"pnpm.{key}")
    return kept


def npm_environment(environ: dict[str, str], found: Settings) -> dict[str, str]:
    kept = {}
    for name, value in environ.items():
        match = re.match(r"p?npm_config_(.+)", name, re.I)
        if not match or not value:
            continue
        if plain(match[1]) in _NPM and not unsafe(value):
            kept[name] = value
            found.keep("environment", match[1].lower().replace("_", "-"), value)
    return kept


# uv ----------------------------------------------------------------------------------------------


def uv_table(source: dict[str, Any], place: str, registry: str, found: Settings) -> str:
    """Returns the lines of a [tool.uv] table, or of a uv.toml file. Indexes come as [[INDEX]]."""
    lines = []
    for key, value in source.items():
        if key in ("index", "index-url", "extra-index-url"):
            continue
        if plain(key) in _UV and not unsafe(str(value)):
            lines.append(f"{key} = {_toml(value)}")
            found.keep(place, key, value)
        else:
            found.drop(place, key)
    indexes: list[tuple[str, bool]] = []
    for entry in source.get("index", []):
        if entry.get("explicit"):
            found.drop(place, "explicit-index")
        else:
            indexes.append((entry.get("url", ""), bool(entry.get("default"))))
    indexes += [(url, False) for url in source.get("extra-index-url", [])]
    if "index-url" in source:
        indexes.append((source["index-url"], True))
    if indexes:
        found.used.append(f"package indexes ({place})")
    for url, is_default in indexes:
        found.default_index = found.default_index or is_default
        lines += ["[[INDEX]]", f"url = {_toml(pypi_root(url, registry, found))}"]
        lines += [f"default = {_toml(is_default)}"]
    return "\n".join([*lines, ""])


def pypi_root(url: str, registry: str, found: Settings) -> str:
    if urlsplit(url).hostname in PUBLIC_HOSTS:
        found.public_index = True
        return f"{registry}/pypi/"
    found.private_index = True
    return f"{registry}/pypi-private/"


def _toml(value: Any) -> str:
    if isinstance(value, dict):
        return "{ " + ", ".join(f"{json.dumps(k)} = {_toml(v)}" for k, v in value.items()) + " }"
    if isinstance(value, list):
        return "[" + ", ".join(_toml(v) for v in value) + "]"
    if isinstance(value, datetime | date):
        return json.dumps(value.isoformat())
    return json.dumps(value)


def uv_file(text: str, is_pyproject: bool) -> dict[str, Any]:
    data = tomllib.loads(text)
    table = data.get("tool", {}).get("uv", {}) if is_pyproject else data
    return dict(table)


def uv_environment(environ: dict[str, str], found: Settings) -> dict[str, str]:
    kept = {}
    for name, value in environ.items():
        if name.startswith("UV_") and value:
            key = name.removeprefix("UV_")
            if plain(key) in _UV and not unsafe(value):
                kept[name] = value
                found.keep("environment", key.lower().replace("_", "-"), value)
            elif "INDEX" in key:
                found.drop("environment", name if "PASSWORD" not in name else "password")
    return kept


# pip ---------------------------------------------------------------------------------------------


def pip_settings(
    config_list: str, requirements: str, registry: str, found: Settings
) -> tuple[dict[str, str], list[str]]:
    """Turns the output of `pip config list` into variables, and keeps option lines of requirements.txt.

    pip gives [install] priority over [global], and the environment priority over both.
    """
    merged: dict[str, tuple[int, str]] = {}
    for line in config_list.splitlines():
        match = re.match(r"(\S+?)\.(\S+?)='(.*)'$", line)
        if not match or match[1] not in ("global", "install", ":env:"):
            continue
        rank = ("global", "install", ":env:").index(match[1])
        if match[2] not in merged or merged[match[2]][0] <= rank:
            merged[match[2]] = (rank, match[3].replace("\\n", " "))
    env = {}
    index, extra = "https://pypi.org/simple", ""
    for key, (rank, value) in merged.items():
        place = "environment" if rank == 2 else "pip configuration"
        if key == "index-url":
            index = value
            found.used.append(f"index-url ({place})")
        elif key == "extra-index-url":
            extra = value
            found.used.append(f"extra-index-url ({place})")
        elif plain(key) in _PIP and not unsafe(value):
            env["PIP_" + key.upper().replace("-", "_")] = value
            found.keep(place, key, value)
        elif key != "config-file":
            found.drop(place, key)
    options = []
    place = "requirements.txt"
    for line in requirements.splitlines():
        match = re.match(r"\s*(--?[a-z-]+)(?:[ =]+(.*?))?\s*(?:\s#.*)?$", line)
        if not match:
            continue
        flag, value = match[1], match[2] or ""
        if flag in ("-i", "--index-url"):
            index = value
            found.used.append(f"--index-url ({place})")
        elif flag == "--extra-index-url":
            extra += " " + value
            found.used.append(f"--extra-index-url ({place})")
        elif plain(flag) in _PIP and not unsafe(value):
            options.append(f"{flag} {value}".strip())
            found.keep(place, flag.lstrip("-"), value or "true")
        else:
            found.drop(place, flag)
    env["PIP_INDEX_URL"] = pypi_root(index, registry, found)
    if extra.split():
        env["PIP_EXTRA_INDEX_URL"] = " ".join(pypi_root(url, registry, found) for url in extra.split())
    return env, options


# The configured cooldown --------------------------------------------------------------------------


@dataclass(frozen=True)
class Window:
    """The cooldown that the settings ask for. `days` is None if the value could not be read."""

    days: float | None
    source: str
    native: bool  # written in a setting that this package manager has


AGE_KEYS = {
    "npm": ("minreleaseage", "before"),
    "pnpm": ("minimumreleaseage",),
    "uv": ("excludenewer",),
    "pip": ("uploadedpriorto",),
}
FAMILY = {"npm": ("npm", "pnpm"), "pnpm": ("pnpm", "npm"), "uv": ("uv",), "pip": ("pip",)}


def window(manager: str, layers: Iterable[tuple[str, str, Any]], now: datetime) -> Window | None:
    """`layers` starts with the place that has the highest priority."""
    layers = list(layers)
    for owner in FAMILY[manager]:
        for place, key, value in layers:
            if key in AGE_KEYS[owner] and value is not False:
                reader: Callable[[str, datetime], float | None] = _days if key == "minreleaseage" else _age
                if key == "minimumreleaseage":
                    reader = _minutes
                return Window(reader(str(value), now), f"{key_name(key)} in {place}", owner == manager)
    return None


def key_name(key: str) -> str:
    names = [*NPM_KEYS, *UV_KEYS, *PIP_KEYS]
    return next((name for name in names if plain(name) == key), key)


def _days(value: str, _: datetime) -> float | None:
    return float(value) if re.fullmatch(r"\d+(\.\d+)?", value) else None


def _minutes(value: str, _: datetime) -> float | None:
    return float(value) / 1440 if re.fullmatch(r"\d+(\.\d+)?", value) else None


_UNITS = {"second": 1 / 86400, "minute": 1 / 1440, "hour": 1 / 24, "day": 1.0, "week": 7.0}


def _age(value: str, now: datetime) -> float | None:
    """A date, an ISO 8601 duration such as P7D, or a duration such as "7 days"."""
    value = value.strip()
    iso = re.fullmatch(r"P(?:(\d+)W)?(?:(\d+)D)?(?:T(?:(\d+)H)?(?:(\d+)M)?(?:(\d+)S)?)?", value, re.I)
    if iso and any(iso.groups()):
        weeks, days, hours, minutes, seconds = (int(part or 0) for part in iso.groups())
        return weeks * 7 + days + hours / 24 + minutes / 1440 + seconds / 86400
    words = re.fullmatch(r"(\d+)\s*(second|minute|hour|day|week)s?", value, re.I)
    if words:
        return int(words[1]) * _UNITS[words[2].lower()]
    try:
        moment = datetime.fromisoformat(value)
    except ValueError:
        return None
    if moment.tzinfo is None:
        moment = moment.astimezone() if "T" in value or " " in value else moment.replace(tzinfo=UTC)
    return max((now - moment).total_seconds() / 86400, 0.0)
