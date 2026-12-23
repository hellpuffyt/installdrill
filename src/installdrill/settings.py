"""Reads a developer's package-manager settings and makes a copy that is safe to use in a drill.

Only settings named in the lists below are copied. Everything else stays out, so a credential in a
place this tool has never heard of stays out too. A setting that stays out and is not known to be
harmless is a doubt: no check may end in "held" then. Every registry address is replaced by an address of
the loopback registry. Files are only read, never written.
"""

import json
import re
import textwrap
import tomllib
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from typing import Any
from urllib.parse import urlsplit

NPM_KEYS = """
    min-release-age min-release-age-exclude before minimum-release-age minimum-release-age-exclude
    minimum-release-age-strict minimum-release-age-ignore-missing-time reference-time trust-policy
    trust-policy-exclude trust-policy-ignore-after trust-lockfile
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
# Settings that are left out although they are harmless: they cannot change which test package arrives.
# Each was looked up in the package manager's own documentation on 23 December 2026. "explicit-index"
# stands for an index with `explicit = true`. Those that `npm run` and `uv run` set by themselves are
# not documented; tests/test_installs.py tries them.
SET_BY_RUNNERS = {"npm": ["npm-version", "local-prefix", "global-prefix"], "uv": ["run-recursion-depth"]}
HARMLESS = {
    "npm": """
        access allowed-deprecated-versions audit audit-config audit-level auth-type
        auto-install-peers bin-links browser ca cache cache-dir cache-max cache-min cafile catalog
        catalog-mode catalogs cert child-concurrency color commit-hooks dedupe-direct-deps
        deploy-all-files depth editor enable-pre-post-scripts engine-strict extend-node-path
        fetch-retries fetch-retry-factor fetch-retry-maxtimeout fetch-retry-mintimeout fetch-timeout
        foreground-scripts format-package-lock fund git git-checks git-tag-version global-bin-dir
        global-dir globalconfig heading hoist-pattern http-proxy https-proxy
        ignore-workspace-root-check init-author-email init-author-name init-author-url init-license
        init-module init-type init-version init.author.email init.author.name init.author.url
        init.license init.module init.version key legacy-peer-deps link-workspace-packages
        local-address loglevel logs-dir logs-max maxsockets message modules-dir network-concurrency
        no-proxy node-gyp node-version noproxy omit optional overrides package-extensions
        package-import-method patched-dependencies peer-dependency-rules prefer-offline prefix
        production progress provenance proxy public-hoist-pattern reporter save save-peer
        save-workspace-protocol shared-workspace-lockfile sign-git-commit sign-git-tag state-dir
        store-dir strict-peer-dependencies strict-peer-deps strict-ssl supported-architectures
        tag-version-prefix timing umask unicode update-config update-notifier user-agent userconfig
        virtual-store-dir workspace-concurrency workspaces
    """.split(),
    "uv": """
        add-bounds allow-insecure-host build-backend build-constraint-dependencies cache-dir cache-keys
        check-url compile-bytecode http-proxy https-proxy no-proxy
        concurrent-builds concurrent-downloads concurrent-installs conflicts constraint-dependencies
        credentials-dir default-groups dependency-groups dev-dependencies environments
        explicit-index http-connect-timeout http-retries http-timeout keyring-provider link-mode
        managed managed-python no-cache no-managed-python no-progress override-dependencies package
        pip project-environment publish-url python python-bin-dir python-downloads
        python-install-dir python-install-mirror python-preference required-environments sources
        system-certs system-python tool-bin-dir tool-dir trusted-publishing workspace
    """.split(),
    "pip": """
        break-system-packages cache-dir cert client-cert
        disable-pip-version-check e editable hash keyring-provider log no-cache-dir no-color
        no-input no-warn-script-location prefix progress-bar proxy python quiet require-hashes
        require-virtualenv retries root-user-action target timeout trusted-host user verbose
    """.split(),
}
# The names that the documentation gives to credentials. Any other name that only looks like one is
# hidden as well, but it could be a setting that matters.
CREDENTIALS = re.compile(
    r"(?://\S+:|[._-]*)(?:_auth|_?authtoken|_?password|username|email|certfile|keyfile|tokenhelper)"
    r"|index-.+-(?:username|password)|publish-(?:username|password|token)",
    re.I,
)
PUBLIC_HOSTS = {"pypi.org", "pypi.python.org", "registry.npmjs.org", "registry.yarnpkg.com"}


def plain(key: str) -> str:
    """minimumReleaseAge, minimum-release-age and MINIMUM_RELEASE_AGE are one setting."""
    return key.lower().replace("-", "").replace("_", "").removesuffix("[]")


_NPM = {plain(k) for k in NPM_KEYS}
_UV = {plain(k) for k in UV_KEYS}
_PIP = {plain(k) for k in PIP_KEYS}
_HARMLESS = {
    family: {plain(k) for k in [*keys, *SET_BY_RUNNERS.get(family, [])]} for family, keys in HARMLESS.items()
}


@dataclass
class Settings:
    """What was found, for one package manager."""

    family: str = "npm"  # or "uv" or "pip"; pnpm belongs to npm
    used: list[str] = field(default_factory=list)
    left_out: list[str] = field(default_factory=list)
    doubts: list[str] = field(default_factory=list)  # left out, and may weaken a protection
    values: list[tuple[str, str, Any]] = field(default_factory=list)  # place, plain key, value
    scopes: set[str] = field(default_factory=set)
    npm_registry: str = ""  # stands in for the default registry; the first place that sets it wins
    public_index: bool = False
    private_index: bool = False
    default_index: bool = False  # uv: something replaces pypi.org

    def keep(self, place: str, key: str, value: Any) -> None:
        self.used.append(f"{key} ({place})")
        self.values.append((place, plain(key), value))

    def drop(self, place: str, key: str, line: int = 0) -> None:
        """Only the name is noted. A name that could be or contain a credential is described instead."""
        harmless = plain(key.removeprefix("pnpm.").lstrip("-")) in _HARMLESS[self.family]
        if CREDENTIALS.fullmatch(key):
            harmless, key = True, "a credential"
        elif not harmless and re.search(r"auth|passw|token|user|secret|cert|key", key, re.I):
            key = "a setting whose name is hidden because it looks like a credential"
        elif not re.fullmatch(r"-{0,2}[A-Za-z][\w.-]{0,40}", key):
            key = "a line that installdrill cannot read"
        note = f"{key} ({place}{f', line {line}' if line else ''})"
        if not harmless and note not in self.doubts:
            self.doubts.append(note)
        if note not in self.left_out:
            self.left_out.append(note)


def unsafe(text: str) -> bool:
    """Values that hold an address or refer to an environment variable are not copied."""
    return "://" in text or "${" in text


# npm and pnpm ------------------------------------------------------------------------------------


def npmrc(text: str, place: str, registry: str, found: Settings) -> str:
    """The line for the default registry is not included, see `npm_registry`."""
    lines = []
    default = ""
    for number, raw in enumerate(re.split(r"\r\n|\r|\n", text), 1):
        if not raw.strip() or raw.strip()[0] in "#;":
            continue
        if re.fullmatch(r"\[[^\]]*\]\s*", raw):
            # npm and pnpm put everything below a [section] in a group that they never read.
            found.left_out.append(f"everything below a [section] line, which is ignored ({place})")
            break
        left, equals, right = raw.partition("=")
        key, value = _uncommented(left).strip("\"'"), _uncommented(right)
        scope = re.fullmatch(r"(@[\w.~-]+):registry", key)
        if key == "registry" or key.endswith(":registry"):
            if not value or "${" in value or not (scope or key == "registry"):
                found.drop(place, "registry", number)
            elif scope:
                lines.append(f"{key}={_npm_root(value, registry)}")
                found.scopes.add(scope[1])
                found.used.append(f"registry of one scope ({place})")
            else:
                default = _npm_root(value, registry)
                found.used.append(f"registry ({place})")
        elif plain(key) in _NPM and not unsafe(value):
            lines.append(f"{key}={value}" if equals else key)
            found.keep(place, key.removesuffix("[]"), value.strip("\"'") or "true")
        else:
            found.drop(place, key if equals else "", number)
    found.npm_registry = found.npm_registry or default
    return "\n".join([*lines, ""])


def _uncommented(text: str) -> str:
    """In .npmrc a comment may follow a value, unless the value is in quotes."""
    text = text.strip()
    if text[:1] in ('"', "'") and text[-1] == text[0]:
        return text
    return re.split(r"(?<!\\)[;#]", text)[0].strip()


def _npm_root(url: str, registry: str) -> str:
    public = urlsplit(url.strip("\"'")).hostname in PUBLIC_HOSTS
    return f"{registry}/{'npm' if public else 'npm-private'}/"


def pnpm_yaml(text: str, place: str, registry: str, found: Settings) -> str:
    """Copies whole top-level blocks of a pnpm YAML file.

    shortcut: splits blocks at the lines with the least indentation; anything else, such as flow
    style, is reported as unreadable. Use a YAML parser if that turns out to matter.
    """
    blocks: list[tuple[str, list[str]]] = []
    content = [
        line
        for line in text.splitlines()
        if line.strip() and not line.lstrip().startswith("#") and line.strip() not in ("---", "...")
    ]
    for line in textwrap.dedent("\n".join(content)).splitlines():
        top = re.match(r"""["']?([A-Za-z][\w.-]*)["']?\s*:(?:\s|$)""", line)
        if top:
            blocks.append((top[1], [line]))
        elif blocks and line[0] in " \t-]}":
            blocks[-1][1].append(line)
        else:
            found.drop(place, "")
    out: list[str] = []
    for key, lines in blocks:
        block = "\n".join(lines)
        if key == "packages":
            out.append("packages: ['.']")
        elif key == "registries":
            out.append("registries:")
            if lines[0].partition(":")[2].partition(" #")[0].strip() or "${" in block:
                found.drop(place, key)  # on one line, or depends on a variable
            default = re.search(r"""^\s+["']?default["']?\s*:\s*(\S+)""", block, re.M)
            if default:
                root = _npm_root(default[1], registry)
                out.append(f"  default: {root}")
                found.npm_registry = found.npm_registry or root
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
        elif key in source:
            found.drop(place, key)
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


def npm_environment(environ: dict[str, str], registry: str, found: Settings) -> dict[str, str]:
    kept = {}
    for name, value in environ.items():
        match = re.match(r"p?npm_config_(.+)", name, re.I)
        if not match or not value:
            continue
        key = match[1].lower().replace("_", "-")
        if key == "registry":
            found.npm_registry = _npm_root(value, registry)
            found.used.append("registry (environment)")
        elif plain(key) in _NPM and not unsafe(value):
            kept[name] = value
            found.keep("environment", key, value)
        else:
            found.drop("environment", key)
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
    indexes: list[tuple[str, bool, list[str]]] = []
    for entry in source.get("index", []):
        if entry.get("explicit"):
            found.drop(place, "explicit-index")
            continue
        extra = []
        for key, value in entry.items():
            if key == "exclude-newer":  # overrides the general cooldown for this index
                extra.append(f"{key} = {_toml(value)}")
                found.keep(f"an index of {place}", key, value)
            elif key not in ("name", "url", "default", "explicit", "authenticate", "publish-url"):
                found.drop(f"an index of {place}", key)
        indexes.append((entry.get("url", ""), bool(entry.get("default")), extra))
    indexes += [(url, False, []) for url in source.get("extra-index-url", [])]
    if "index-url" in source:
        indexes.append((source["index-url"], True, []))
    if indexes:
        found.used.append(f"package indexes ({place})")
    for url, is_default, extra in indexes:
        found.default_index = found.default_index or is_default
        lines += ["[[INDEX]]", f"url = {_toml(pypi_root(url, registry, found))}"]
        lines += [f"default = {_toml(is_default)}", *extra]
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
            elif key not in ("CONFIG_FILE", "NO_CONFIG"):  # these two are followed, see Uv.load
                found.drop("environment", key.lower().replace("_", "-"))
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
        match = re.match(r"""(\S+?)\.(\S+?)=(?:'(.*)'|"(.*)")$""", line)
        if not match or match[1] not in ("global", "install", ":env:"):
            continue
        rank = ("global", "install", ":env:").index(match[1])
        if match[2] not in merged or merged[match[2]][0] <= rank:
            merged[match[2]] = (rank, (match[3] or match[4] or "").replace("\\n", " "))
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
    for number, line in enumerate(requirements.splitlines(), 1):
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
            found.drop(place, flag, number)
    env["PIP_INDEX_URL"] = pypi_root(index, registry, found)
    if extra.split():
        env["PIP_EXTRA_INDEX_URL"] = " ".join(pypi_root(url, registry, found) for url in extra.split())
    return env, options


# The configured cooldown --------------------------------------------------------------------------


@dataclass(frozen=True)
class Window:
    """The cooldown that the settings ask for. `days` is None if the value could not be read."""

    days: float | None
    written: str  # in the unit of the setting, because minutes meant as days are a common mistake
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
                days = reader(str(value), now)
                return Window(
                    days, _written(key, value, days), f"{key_name(key)} in {place}", owner == manager
                )
    return None


def _written(key: str, value: Any, days: float | None) -> str:
    if days is None:
        return ""
    if key == "minreleaseage":
        return f"{value} days"
    in_days = f"{days:.3g} days"
    if key == "minimumreleaseage":
        return f"{value} minutes" + (f" ({in_days})" if days >= 1 else "")
    return f"{value}" if _WORDS.fullmatch(str(value)) else f"{in_days} ({value})"


def key_name(key: str) -> str:
    names = [*NPM_KEYS, *UV_KEYS, *PIP_KEYS]
    return next((name for name in names if plain(name) == key), key)


def _days(value: str, _: datetime) -> float | None:
    return float(value) if re.fullmatch(r"\d+(\.\d+)?", value) else None


def _minutes(value: str, _: datetime) -> float | None:
    return float(value) / 1440 if re.fullmatch(r"\d+(\.\d+)?", value) else None


_WORDS = re.compile(r"(\d+)\s*(second|minute|hour|day|week)s?", re.I)
_UNITS = {"second": 1 / 86400, "minute": 1 / 1440, "hour": 1 / 24, "day": 1.0, "week": 7.0}


def _age(value: str, now: datetime) -> float | None:
    """A date, an ISO 8601 duration such as P7D, or a duration such as "7 days"."""
    value = value.strip()
    iso = re.fullmatch(r"P(?:(\d+)W)?(?:(\d+)D)?(?:T(?:(\d+)H)?(?:(\d+)M)?(?:(\d+)S)?)?", value, re.I)
    if iso and any(iso.groups()):
        weeks, days, hours, minutes, seconds = (int(part or 0) for part in iso.groups())
        return weeks * 7 + days + hours / 24 + minutes / 1440 + seconds / 86400
    words = _WORDS.fullmatch(value)
    if words:
        return int(words[1]) * _UNITS[words[2].lower()]
    try:
        moment = datetime.fromisoformat(value)
    except ValueError:
        return None
    if moment.tzinfo is None:
        moment = moment.astimezone() if "T" in value or " " in value else moment.replace(tzinfo=UTC)
    return max((now - moment).total_seconds() / 86400, 0.0)
