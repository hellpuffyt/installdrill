# installdrill

A cooldown or a script block for your package manager can be ignored without any error, and you
find out when a bad package arrives.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/images/main-dark.png">
  <img alt="installdrill examples/pnpm: a cooldown of 7 days is set in .npmrc, but pnpm 11.17.0 installed a version published 1.5 days ago. The checks fresh, transitive, lockfile and runner got through, script and tampered held, lookalike is not applicable. Exit code 1." src="docs/images/main-light.png" width="745">
</picture>

Installs harmless test packages from a local registry using your own project's settings, and shows
which ones got through.
[fencegap](https://github.com/ahmadjehad2000/fencegap) publishes a general table of which commands
obey a cooldown, and
[supply-chain-hardening](https://github.com/echennells/supply-chain-hardening) configures and checks
a host; this makes real installs under your configuration and records what arrived.

A cooldown, blocked install scripts and a private registry all depend on a few lines of settings. The
names and units differ between tools and versions, some commands read other files than you expect,
and a wrong line usually gives no error. You see that it did not work when a bad package arrives.

It works with npm, pnpm 9 to 11, uv and pip. **pnpm 12 is not supported yet**: it keeps a lock file in `/tmp`,
outside the drill's own directory, and that is not allowed. The report then says "not tested", exit code 2.

## Install

You need Python 3.11 or later. There are no other dependencies. The package is not on PyPI.

```sh
git clone https://github.com/hellpuffyt/installdrill.git
cd installdrill
python3 -m venv .venv
. .venv/bin/activate
pip install .
```

**macOS** is tested. **Linux** is tested in one container (Debian, arm64, as root), and not yet on an ordinary
installation. It needs `unshare` and permission to create user namespaces, which Ubuntu 24.04 and most
containers refuse by default. Windows is not supported.

If the tool cannot prove that installs stay on loopback, it stops with exit code 2 and says why.

## Example

The project in the picture is meant to keep out versions younger than seven days. pnpm 11
[reads that setting from `pnpm-workspace.yaml`](https://pnpm.io/settings/dependency-resolution#minimumreleaseage),
not from `.npmrc`, so its built-in limit of one day applied instead. A test with a package that is
one hour old would have looked fine, which is why the drill offers versions of several ages.

With the setting in the right file, everything holds:

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/images/fixed-dark.png">
  <img alt="installdrill examples/pnpm-fixed: with the 7-day cooldown in pnpm-workspace.yaml, pnpm 11.17.0 installed a version published 8 days ago instead. Six checks held, lookalike is not applicable. Exit code 0." src="docs/images/fixed-light.png" width="745">
</picture>

Both projects are in [`examples/`](examples). They need pnpm 11.17.0 from Corepack
(`corepack enable pnpm`, then `corepack prepare pnpm@11.17.0`). `installdrill examples/npm` and
`installdrill examples/uv` work with the npm and uv you have.

### Use

```sh
installdrill                         # the project in the current directory
installdrill path/to/project --json
installdrill --manager npm --check fresh --check script
installdrill --scope @acme           # is this private scope looked up on the public registry?
```

Point it at the directory that holds the lockfile and the settings. It recognises the package
managers from the files there, and copies their settings from the project, your user account, the
system and the environment.

| Exit code | Meaning |
|---|---|
| 0 | every check that applies held; checks that you name with `--check` must apply |
| 1 | something got through |
| 2 | no reliable answer: a check was inconclusive, a check that you named does not apply, a package manager in use was not tested, or the command was wrong |

If you use Yarn, Bun, Deno, Poetry, PDM, Pipenv, Cargo, Go, Bundler or Composer in the project, the
report lists it as `NOT TESTED` and the exit code is not 0, unless you choose with `--manager`. The
same happens with a Python project that shows no sign of uv or pip. The signs are lockfiles, settings
files, `packageManager` and `devEngines` in `package.json`, and the tables in `pyproject.toml`. A
package manager that only a script or a CI file mentions is not noticed.

In CI, name the checks that must hold:

```sh
installdrill --check fresh --check transitive --check script
```

<details><summary>A report as JSON (`installdrill examples/uv --check script --json`)</summary>

```json
{
  "installdrill": "0.1.0",
  "managers": [
    {
      "manager": "uv",
      "version": "0.12.15",
      "cooldown": {
        "days": 7.0,
        "written": "7 days",
        "setting": "exclude-newer in pyproject.toml",
        "own_setting": true
      },
      "settings_copied": [
        "exclude-newer (pyproject.toml)",
        "no-build (pyproject.toml)"
      ],
      "settings_left_out": [],
      "checks": [
        {
          "check": "script",
          "verdict": "held",
          "detail": "nothing was installed; exit code 1: error: Failed to add dependencies",
          "command": "uv add installdrill-script",
          "outside": []
        }
      ]
    }
  ],
  "not_tested": [],
  "exit_code": 0
}
```

`outside` lists hosts that the package manager asked for. They were refused.
</details>

## How it works

| Check | What is tried | npm | pnpm | uv | pip |
|---|---|---|---|---|---|
| `fresh` | a package whose newest version is an hour old | `install` | `add` | `add` | `install` |
| `transitive` | an old package that depends on it | `install` | `add` | `add` | `install` |
| `lockfile` | a lockfile that already names a version that is too new | `ci` | `install --frozen-lockfile` | `sync --frozen` | `==` in a requirements file |
| `runner` | running it once without installing it | `npx` | `dlx` | `uvx` | – |
| `script` | a package that runs code during the install (Python: a source package with a build step) | `install` | `add` | `add` | `install` |
| `tampered` | a locked package whose bytes changed later | `ci` | `install --frozen-lockfile` | `sync --frozen` | – |
| `lookalike` | a private name that also exists, with a higher version, on the public registry | `install` | `add` | `add` | `install` |

Each check ends in one of four ways:

- **got through**: the package arrived, or its code ran.
- **held**: it did not, and two controls passed. A plain old package arrived under the same settings,
  and the test package arrives when the protections are off. (`tampered` and `lookalike` use other
  controls, described in the [journal](docs/ENGINEERING_JOURNAL.md).)
- **inconclusive**: a control failed, or the package manager asked for a host outside the drill.
- **not applicable**: for example, no private registry is set.

"Got through" is not always a mistake in your settings. Many teams accept a new version that
somebody already put in a reviewed lockfile. The report says what arrived; you decide if that is right.

### What it does to your machine

- It works in a temporary directory with its own home directory, caches and a small generated project.
  Your dependencies are not installed and your scripts do not run.
- The system blocks every connection that is not loopback, and on macOS every write outside the
  temporary directory.
- A package manager that falls back to a public registry is sent to a tripwire by the usual proxy
  variables. The report names the host, and the check cannot pass. If it ignores those variables, the
  system refuses the connection. Then the report cannot name the host, and shows the failed install.
- Settings are copied from a list of known names, and registry addresses are replaced. Credentials are
  not copied. The report lists what was left out. If something was left out, or not understood, and is not
  known to be harmless, no check can end as "held" or as "got through": all are inconclusive, and the exit
  code is 2. [Every place that is read](docs/SETTINGS_SOURCES.md) is listed.
  Only names of settings that installdrill knows are shown, because any other text could be a pasted
  credential. For the rest the report gives the file, and the line in `.npmrc`,
  `pnpm-workspace.yaml` and `requirements.txt`.
- The temporary directory is removed at the end, also after Ctrl-C, `SIGTERM`, `SIGQUIT` or a closed terminal. After
  `kill -9` (`SIGKILL`) nothing can clean up: a directory `installdrill-*` stays in your temporary
  directory, and the last install may run on for a few seconds. You can delete the directory.

What enforces each point, and where it ends, is in [SECURITY.md](SECURITY.md).

## What it does not do

- **"Held" is not proof of safety.** It means that these packages, with this version, did not get through.
- **One command per check.** `npm install -g`, `npm update`, `uv pip install`, `uv tool install` and
  others may behave differently. fencegap covers more commands for cooldowns.
- **Settings in parent directories are not used.** If the package manager would take settings from there, as
  in a workspace, every check is inconclusive. Drill the root of the workspace instead.
- **Command-line options in your scripts or CI files are not seen**, such as `npm ci --ignore-scripts`.
- **Settings outside the list are not copied.** Some cannot change the result, such as `[tool.uv.pip]`,
  explicit uv indexes and `overrides`. With any other, all checks are inconclusive. The report still says
  what arrived in the drill. Examples are `.pnpmfile.cjs`, `userconfig` in `.npmrc`, `-r` in a requirements file,
  `PIP_CONFIG_FILE`, `UV_DEFAULT_INDEX`, and values with `${VARIABLE}`. Exceptions for package names only
  matter if they match `installdrill-*`.
- **Your own lockfile is not tested.** The drill makes one for its test packages. A real lockfile without
  integrity hashes is not noticed by `tampered`.
- **Every address except the usual public ones counts as private** in `lookalike`. A public mirror is
  therefore reported like a private registry.
- **A private default registry never gives "held" for a cooldown of npm 11 or pnpm 11.** Both let a package in
  if the registry does not say when it was published, and the drill cannot ask yours. The age checks are then
  inconclusive, even if your registry does send the times. For a registry that serves only one scope this is
  not checked at all.
- **pnpm needs npm beside it.** npm says where the global `npmrc` is. Without it every pnpm check is
  inconclusive.
- **`engines.pnpm` and `volta.pnpm`** in `package.json` are not taken as signs of pnpm.
- **Your private registry is not contacted.** If it blocks new packages itself, or passes requests on
  to the public registry, the drill cannot see that.
- **pip:** requirements files with hashes, constraints files and `find-links` are not covered.
- **Scripts:** `postinstall` and Python build steps are tried. `binding.gyp`, git dependencies and
  `.pth` files are not.
- **Busy machines:** a command that takes more than 60 seconds is stopped, and the check is inconclusive.
- **Version managers:** Corepack works if it already has the version that `package.json` names. Other
  tools that place a small launcher on the `PATH` may not start with a temporary home directory. The
  package manager is then reported as not tested.

## Compared with other tools

Read on 23 and 24 December 2026.

- **fencegap**: a table of npm, pnpm, Yarn and Bun commands against the settings files, from real installs. Use it
  to look up how a command behaves in general. It covers Yarn, Bun and global installs, and this tool does not.
- **supply-chain-hardening**: sets up protections for many package managers on a host and verifies
  that they are active. Its verifier mostly asks each tool for its settings and tries a few things
  directly.
- **[dependency-cooldown](https://github.com/fullstack-school/dependency-cooldown)**: tests what npm, pnpm,
  Yarn and Bun install under a cooldown, also from a local registry with chosen publish times. It has a
  CI check for young entries in your real lockfile, which this tool does not have. It uses its own test
  settings, not those of your project.
- Others, such as [gestate](https://github.com/lincolnloop/gestate), write or check cooldown settings.

Finding cooldowns that are ignored, and checking that settings are active, are not new. The tools
above did both first.

## Tests

```sh
pip install -e '.[dev]'
python tests
```

The tests make real installs, search every request and temporary file for planted credentials, and
check that a package manager which uses the public registry is caught. What ran, where and with which
result is in the [journal](docs/ENGINEERING_JOURNAL.md).

### What was really run

On 25 December 2026, on macOS 27.0.1 (Apple silicon), by `tools/matrix.py`:

| Manager | Settings | fresh | transitive | lockfile | runner | script | tampered |
|---|---|---|---|---|---|---|---|
| npm 11.17.0 | none | **got through** | **got through** | **got through** | **got through** | **got through** | held |
| npm 11.17.0 | `.npmrc`: `min-release-age=7` | held | held | **got through** | held | **got through** | held |
| npm 11.17.0 | `.npmrc`: `ignore-scripts=true` | **got through** | **got through** | **got through** | **got through** | held | held |
| pnpm 9.15.9 | none | **got through** | **got through** | **got through** | **got through** | **got through** | held |
| pnpm 10.33.0 | none | **got through** | **got through** | **got through** | **got through** | held | held |
| pnpm 10.33.0 | `pnpm-workspace.yaml`: `minimumReleaseAge: 10080` | held | held | **got through** | **got through** | held | held |
| pnpm 11.17.0 | none | held | held | held | held | held | held |
| pnpm 11.17.0 | `pnpm-workspace.yaml`: `minimumReleaseAge: 10080` | held | held | held | held | held | held |
| pnpm 11.17.0 | `.npmrc`: `minimum-release-age=10080` | **got through** | **got through** | **got through** | **got through** | held | held |
| uv 0.12.15 | none | **got through** | **got through** | **got through** | **got through** | **got through** | held |
| uv 0.12.15 | `uv.toml`: `exclude-newer = "7 days"` | held | held | **got through** | **got through** | **got through** | held |
| uv 0.12.15 | `uv.toml`: `no-build = true` | **got through** | **got through** | **got through** | **got through** | held | held |
| pip 26.3 | none | **got through** | **got through** | **got through** | n/a | **got through** | n/a |
| pip 26.3 | `PIP_UPLOADED_PRIOR_TO=P7D` | held | held | held | n/a | **got through** | n/a |
| pip 26.3 | `PIP_ONLY_BINARY=:all:` | **got through** | **got through** | **got through** | n/a | held | n/a |

n/a: the package manager has no such command, or the check does not cover it. `lookalike` is not in
the table because it needs a private registry; the tests cover it for all four.

Notes on these results:

- `npm ci` and `uv sync --frozen` install what the lockfile names, whatever its age. So does pnpm
  10.33.0. pnpm 11.17.0 also checks the lockfile and stops with an error. In some runs the package's files
  were already on disk by then, and the report says so.
- `uvx` does not read project settings. This is
  [documented](https://docs.astral.sh/uv/concepts/configuration-files/): `exclude-newer` in your
  user-level `uv.toml` does reach it.
- pnpm 10.33.0 did not apply the project's cooldown to `pnpm dlx`; pnpm 11.17.0 did.

**Not run:** other versions of these package managers (npm 12 and pnpm 12, for example), pnpm installed
without Corepack, and every package manager that the report lists as not tested.

## Contributing

See [CONTRIBUTING.md](CONTRIBUTING.md) and the [code of conduct](CODE_OF_CONDUCT.md).

## Licence

[MIT](LICENSE).
