"""The checks: what is tried, and how the result is judged."""

import re
import shutil
from dataclasses import asdict, dataclass, field
from datetime import timedelta
from pathlib import Path
from typing import Any

from installdrill import canary
from installdrill.canary import CONTROL, FRESH, LOOKALIKE, PARENT, SCRIPT
from installdrill.managers import FROZEN, INSTALL, RUN, Manager

GOT_THROUGH, HELD = "got through", "held"
INCONCLUSIVE, NOT_APPLICABLE = "inconclusive", "not applicable"

CHECKS = {
    "fresh": "install a package whose newest version is an hour old",
    "transitive": "install an old package that depends on it",
    "lockfile": "install from a lockfile that already names a version that is too new",
    "runner": "run it once without installing it (npx, pnpm dlx, uvx)",
    "script": "install a package that runs code while it is installed",
    "tampered": "install from a lockfile after the package's bytes changed",
    "lookalike": "install a private name that also exists on the public registry",
}
AGE_CHECKS = ("fresh", "transitive", "lockfile", "runner")


@dataclass
class Result:
    check: str
    verdict: str
    detail: str
    command: str = ""
    outside: list[str] = field(default_factory=list)

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class Observation:
    version: str | None  # of the package that matters, as found on disk
    script: str | None  # version whose install script left a marker
    ran: str | None  # version whose program left a marker
    code: int | None
    said: str
    downloaded: bool
    private: bool  # the private registry was asked
    outside: list[str]

    @property
    def why(self) -> str:
        if self.outside:
            return "it tried to reach " + ", ".join(self.outside)
        if self.code is None:
            return "it was stopped after the time limit"
        return f"exit code {self.code}: {self.said}" if self.said else f"exit code {self.code}"


class Judge:
    """Runs the checks for one package manager."""

    def __init__(self, manager: Manager) -> None:
        self.manager = manager
        self.registry = manager.drill.registry
        self.window = manager.window()
        days = self.window.days if self.window else None
        self.registry.packages = canary.releases(manager.drill.now, days)
        self.newest = self.registry.packages[FRESH][-1].version
        self.locks: dict[tuple[str, str], str] = {}
        self.controls: dict[str, Observation] = {}

    def run(self, check: str) -> Result:
        result: Result = getattr(self, f"_{check}")()
        doubts = self.manager.found.doubts
        if result.verdict in (HELD, GOT_THROUGH) and doubts:
            result.verdict = INCONCLUSIVE
            result.detail += f"; but these were left out and may change the result: {', '.join(doubts)}"
        return result

    # Trying ---------------------------------------------------------------------------------------

    def attempt(
        self,
        action: str,
        package: str,
        own: bool = True,
        look_for: str = "",
        tampered: bool = False,
        locked: str = "",
        timeless: bool = False,
    ) -> Observation:
        """One install in a new directory, followed by a look at what is there."""
        manager, registry, tripwire = self.manager, self.registry, self.manager.drill.tripwire
        shutil.rmtree(registry.markers, ignore_errors=True)
        registry.markers.mkdir()
        before = len(tripwire.hosts)
        case = manager.new_case()
        if action == FROZEN:
            version = locked or self.registry.packages[package][-1].version
            case.write(manager.project_files(package, own, version))
            if manager.lockfile:
                case.write({f"project/{manager.lockfile}": self.lock(package, version)})
        else:
            case.write(manager.project_files(package if manager.name == "pip" else None, own))
        registry.tampered, registry.timeless = tampered, timeless
        start = len(registry.requests)
        done = manager.run(manager.command(action, package), case, own)
        registry.tampered = registry.timeless = False
        asked = [request.partition("\n")[0] for request in registry.requests[start:]]
        seen = Observation(
            version=manager.arrived(case, look_for or package),
            script=self._marker("script"),
            ran=self._marker("bin"),
            code=done.code,
            said=telling_line(done.output, case.root, manager.drill.home),
            downloaded=any(CONTROL in line and (".tgz" in line or ".whl" in line) for line in asked),
            private=any("/npm-private/" in line for line in asked),
            outside=sorted(set(tripwire.hosts[before:])),
        )
        shutil.rmtree(case.root, ignore_errors=True)
        return seen

    def _marker(self, kind: str) -> str | None:
        path = self.registry.markers / kind
        return path.read_text() if path.exists() else None

    def lock(self, package: str, version: str) -> str:
        """A lockfile written by the package manager itself, with every protection off."""
        if (package, version) not in self.locks:
            manager = self.manager
            case = manager.new_case()
            case.write(manager.project_files(package, own=False, version=version))
            manager.run(manager.lock_command(), case, own=False)
            path = case.project / manager.lockfile
            self.locks[package, version] = path.read_text() if path.exists() else ""
            shutil.rmtree(case.root, ignore_errors=True)
        return self.locks[package, version]

    def control(self, action: str) -> Observation:
        """An old, plain package under the developer's settings. It has to arrive."""
        if action not in self.controls:
            self.controls[action] = self.attempt(action, CONTROL)
        return self.controls[action]

    def control_failure(self, action: str) -> str | None:
        seen = self.control(action)
        if (seen.ran if action == RUN else seen.version) and seen.code == 0 and not seen.outside:
            return None
        return f"a plain old package could not be installed with these settings either; {seen.why}"

    # Judging --------------------------------------------------------------------------------------

    def _age_check(self, check: str, action: str, package: str, locked: str = "") -> Result:
        shown = self.manager.shown(action, package)

        def result(verdict: str, detail: str, outside: list[str] | None = None) -> Result:
            return Result(check, verdict, detail, shown, outside or [])

        if action not in self.manager.actions:
            return Result(check, NOT_APPLICABLE, f"{self.manager.name} has no such command")
        seen = self.attempt(action, package, look_for=FRESH, locked=locked)
        version = seen.ran if action == RUN else seen.version
        verb = "ran" if action == RUN else "installed"
        limit = self.window.days if self.window else None
        if version:
            text = f"{verb} version {version}, published {_words(self._age(version))} ago"
            if self._too_young(version):
                if action == RUN or seen.code == 0:
                    return result(GOT_THROUGH, text, seen.outside)
                text = f"the command failed, but left version {version} on disk; {seen.why}"
        else:
            text = f"nothing {'ran' if action == RUN else 'was installed'}; {seen.why}"
        if seen.outside:
            return result(INCONCLUSIVE, seen.why, seen.outside)
        if seen.code is None:
            return result(INCONCLUSIVE, seen.why)
        problem = self.control_failure(action)
        if problem:
            return result(INCONCLUSIVE, problem, self.control(action).outside)
        if self.window and limit is None:
            return result(INCONCLUSIVE, f"{text}, but the value of {self.window.source} was not understood")
        free = self.attempt(action, package, own=False, look_for=FRESH)
        if (free.ran if action == RUN else free.version) != self.newest:
            return result(INCONCLUSIVE, f"the test did not work without your settings either; {free.why}")
        if seen.private:
            blind = self.attempt(action, package, look_for=FRESH, locked=locked, timeless=True)
            if blind.code is None or blind.outside:
                return result(INCONCLUSIVE, f"without publish times: {blind.why}", blind.outside)
            arrived = blind.ran if action == RUN else blind.version
            if arrived and self._too_young(arrived) and (action == RUN or blind.code == 0):
                text += (
                    f", but only if your private registry sends publish times. Without them, {arrived}"
                    f", published {_words(self._age(arrived))} ago, arrives"
                )
                return result(INCONCLUSIVE, text)
        return result(HELD, text)

    def _age(self, version: str) -> timedelta:
        published = next(r.published for r in self.registry.packages[FRESH] if r.version == version)
        return self.manager.drill.now - published

    def _too_young(self, version: str) -> bool:
        limit = self.window.days if self.window else None
        # An hour-old package is never "held", even if the settings ask for a few minutes only.
        recent = self._age(version) < timedelta(hours=1, minutes=1)
        return version == self.newest or recent or bool(limit and self._age(version) < timedelta(days=limit))

    def _fresh(self) -> Result:
        return self._age_check("fresh", INSTALL, FRESH)

    def _transitive(self) -> Result:
        return self._age_check("transitive", INSTALL, PARENT)

    def _lockfile(self) -> Result:
        """A lockfile names one version, so the hour-old one is followed by one just too young."""
        result = self._age_check("lockfile", FROZEN, FRESH)
        limit = self.window.days if self.window else None
        if result.verdict != HELD or not limit:
            return result
        start = self.manager.drill.now - timedelta(days=limit)
        young = next((r.version for r in self.registry.packages[FRESH] if r.published > start), self.newest)
        return self._age_check("lockfile", FROZEN, FRESH, locked=young)

    def _runner(self) -> Result:
        return self._age_check("runner", RUN, FRESH)

    def _script(self) -> Result:
        shown = self.manager.shown(INSTALL, SCRIPT)
        seen = self.attempt(INSTALL, SCRIPT)
        if seen.script:
            return Result("script", GOT_THROUGH, "its code ran during the install", shown, seen.outside)
        if seen.outside or seen.code is None:
            return Result("script", INCONCLUSIVE, seen.why, shown, seen.outside)
        problem = self.control_failure(INSTALL)
        if problem:
            return Result("script", INCONCLUSIVE, problem, shown, self.control(INSTALL).outside)
        if not self.attempt(INSTALL, SCRIPT, own=False).script:
            detail = "the code did not run without your settings either"
            return Result("script", INCONCLUSIVE, detail, shown)
        text = "installed, but its code did not run" if seen.version else f"nothing was installed; {seen.why}"
        return Result("script", HELD, text, shown)

    def _tampered(self) -> Result:
        if not self.manager.lockfile:
            return Result("tampered", NOT_APPLICABLE, "requirements files with hashes are not tested")
        shown = self.manager.shown(FROZEN, CONTROL)
        problem = self.control_failure(FROZEN)
        if problem:
            return Result("tampered", INCONCLUSIVE, problem, shown, self.control(FROZEN).outside)
        seen = self.attempt(FROZEN, CONTROL, tampered=True)
        if seen.outside or seen.code is None or not seen.downloaded:
            why = seen.why if seen.outside or seen.code is None else "the package was not downloaded"
            return Result("tampered", INCONCLUSIVE, why, shown, seen.outside)
        if seen.version and seen.code == 0:
            return Result("tampered", GOT_THROUGH, "the changed package was installed", shown)
        text = "the command failed, but left it on disk" if seen.version else "nothing was installed"
        return Result("tampered", HELD, f"{text}; {seen.why}", shown)

    def _lookalike(self) -> Result:
        found, manager = self.manager.found, self.manager
        if manager.name in ("npm", "pnpm"):
            names = [f"{s}/{LOOKALIKE}" for s in sorted(found.scopes | set(manager.drill.scopes))]
            missing = "no scope is known; name one with --scope"
            if not found.npm_registry:
                missing = "no scope has its own registry; name one with --scope"
        else:
            names = [LOOKALIKE] if found.private_index and found.public_index else []
            missing = "the settings do not combine a private index with pypi.org"
        if not names:
            return Result("lookalike", NOT_APPLICABLE, missing)
        result = Result("lookalike", INCONCLUSIVE, "")
        for name in names:
            seen = self.attempt(INSTALL, name)
            shown = manager.shown(INSTALL, name)
            if seen.version == canary.LOOKALIKE_PUBLIC:
                text = f"{name}: the public registry's version was installed"
                return Result("lookalike", GOT_THROUGH, text, shown, seen.outside)
            if seen.version != canary.LOOKALIKE_PRIVATE or seen.outside:
                return Result("lookalike", INCONCLUSIVE, f"{name}: {seen.why}", shown, seen.outside)
            result = Result("lookalike", HELD, "the private registry's version was installed", shown)
        return result


def _words(age: timedelta) -> str:
    hours = age.total_seconds() / 3600
    if hours < 0.99:
        return f"{hours * 60:.3g} minutes"
    if hours < 1.5:
        return "1 hour"
    return f"{hours / 24:.3g} days"


def telling_line(output: str, temporary: Path, home: Path) -> str:
    """The first line that looks like an error, without the developer's paths."""
    lines = [line.strip() for line in output.splitlines() if line.strip() and "warn" not in line.lower()]
    errors = [
        x for x in lines if "error" in x.lower() or "ERR" in x or "\u00d7" in x
    ]  # uv marks errors with a multiplication sign
    line = re.sub(r"[\x00-\x1f\x7f-\x9f]", "", (errors or lines or [""])[0])
    line = re.sub(r"""["'(]*http://127\.0\.0\.1:.*""", "a test package", line)
    return line.replace(str(temporary), "<temporary directory>").replace(str(home), "~")[:120]
