# Where the package managers read settings, and what the drill does with each place

Three reviews found the same kind of mistake: a place that a package manager reads, and the drill
silently did not. This table is meant to be complete for the versions in it.

**How it was made.** npm and pnpm ran an install, a locked install and a one-off run while every file they
opened, or looked for, was recorded (`fs` calls in Node.js). Their variables were searched in their source code.
For pip, `get_configuration_files()` and the option parser in its source code were read. uv is a compiled program:
its [documentation](https://docs.astral.sh/uv/concepts/configuration-files/) was used, and the paths and
variables in the program itself were compared with it. Other versions may read other places.

- **used**: known settings are copied into the drill. Every other setting in that place is a doubt, unless
  it is known to be harmless.
- **doubt**: the place is not used. If it exists, or if it sets what the third column says, the result is
  "inconclusive".
- **own**: the package manager under test reads it itself during the drill.

`tests/test_sources.py` plants a setting in the places marked with a star, one at a time, and fails if the drill
neither uses it nor doubts the result.

## npm 11.17.0

| Place | Drill | Notes |
|---|---|---|
| `.npmrc` of the project \* | used | ignored by npm in a workspace member, see the next line |
| `package.json` in a directory above | doubt | if it has `workspaces`, or if the project has no `package.json` |
| `node_modules` in a directory above | doubt | if the project has no `package.json` |
| `~/.npmrc` \* | used | a `prefix` in it that is relative or contains `${` is a doubt |
| the file in `npm_config_userconfig` \* | used, or a doubt | see below |
| global `npmrc` \* | used, or a doubt | npm is asked where it is, with your `PREFIX`, `DESTDIR` and `npm_config_*`; see below |
| `npmrc` in the directory of npm | own | but a `registry` in it is hidden by the drill |
| `npm_config_*` \* | used | |
| `package.json` of the project | used | `allowScripts`, `packageManager`, `devEngines` |
| `package-lock.json`, `npm-shrinkwrap.json` | not used | the drill makes its own; see the limits in the README |

The drill works in another directory, so it may not find a file under the name that you gave. It is a doubt if
`npm_config_userconfig`, `npm_config_globalconfig` or `npm_config_prefix` is relative (except `~/`) or contains `${`,
which npm replaces, or if one of the first two names a file that does not exist. A relative path in `PREFIX`,
`DESTDIR` or an `XDG_*` variable is a doubt for all package managers.

## pnpm 9.15.9, 10.33.0 and 11.17.0

pnpm 12 is not supported.

| Place | Read by | Drill | Notes |
|---|---|---|---|
| `.npmrc` of the project \* | all | used | 11 reads only registries and credentials from it |
| `pnpm-workspace.yaml` of the project \* | all | used | |
| `pnpm-workspace.yml` \*, `pnpm-workspaces.yaml` \*, `pnpm-workspaces.yml` | 9 only the first, 10, 11 | doubt | looked for, probably to warn about the name |
| any of these four in a directory above \* | all | doubt | |
| `package.json` of the project | all | used | `pnpm`, `packageManager`, `devEngines` |
| `package.yaml` \*, `package.json5` \* | all | doubt | |
| `package.json` in a directory above \* | Corepack | doubt | if it names a version of the package manager and the project does not |
| `.pnpmfile.cjs` \* | all | doubt | it is a program |
| `.pnpmfile.mjs` \* | 11 | doubt | it is a program |
| `~/.pnpmfile.cjs` \*, `~/.pnpmfile.mjs` | 10, 11 | doubt | looked for |
| `~/.npmrc` \* | all | used | 11: registries and credentials |
| the file in `npm_config_userconfig` | 9, 10 | used, and a doubt | whether it counts depends on the version |
| `pnpm_config_userconfig`, `pnpm_config_globalconfig`, `pnpm_config_prefix` | not examined | doubt | |
| `rc` in the configuration directory \* | 9, 10 | used | a `registry` in it counts in 9.15.9 and not in 10.33.0, so it is a doubt |
| `config.yaml` in the configuration directory \* | 11 | used | |
| `auth.ini` in the configuration directory \* | 11 | used | it has priority over `~/.npmrc` |
| global `npmrc` \* | 9, 10 | used, and a doubt | also the one beside Node.js, if npm names another |
| `pnpmrc` in the directory of pnpm | all | own | |
| `npm_config_*` \*, `pnpm_config_*` \* | 9 and 10 the first, 11 the second | used | both are passed on, and pnpm decides |
| `COREPACK_ENABLE_PROJECT_SPEC` \*, `COREPACK_ENABLE_STRICT`, `COREPACK_ENV_FILE` | Corepack | doubt | |
| `.corepack.env` | Corepack | not used | it can contain only variables of Corepack; in a test it did not change the version |

**Settings that are left out and called harmless.** These were looked up in the documentation and in the source code
of 10.33.0 and 11.17.0. Each was then tried alone in a real install, with a cooldown and with everything allowed.
The same version arrived, the script ran or did not run, and changed bytes were refused, all as without the setting.

| Setting | What it does |
|---|---|
| `shellEmulator` | runs a script in pnpm's own shell; whether it runs is decided before |
| `dedupePeers` | shortens the names of peer dependencies in the lockfile; the test packages have none |
| `dedupeInjectedDeps`, `preferWorkspacePackages` | only about packages of your own workspace |
| `cleanupUnusedCatalogs` | removes unused catalog entries from `pnpm-workspace.yaml` after an install |
| `autoDedupe` | exists only from pnpm 12.6.0 on, which is refused; there it can decide which version arrives. Older versions ignore it |
| `minimumReleaseAgeExcludePrune`, `trustPolicyExcludePrune` | remove old exceptions after the lockfile is written. Neither exists in 10.33.0 or 11.17.0, so the installs show only that they are ignored; the rest is from the documentation |

`lockfile` is copied, because it does matter: with `lockfile: false`, pnpm 11.17.0 has no locked install, and those
checks are inconclusive.

The configuration directory is `$XDG_CONFIG_HOME/pnpm`, or else `~/Library/Preferences/pnpm` on macOS and
`~/.config/pnpm` on Linux.

## uv 0.12.15

| Place | Drill | Notes |
|---|---|---|
| `[tool.uv]` in `pyproject.toml` of the project \* | used | |
| `uv.toml` of the project \* | used | uv then ignores `[tool.uv]`, and so does the drill |
| both in a directory above \* | doubt | `pyproject.toml` only if it has `[tool.uv]` |
| `~/.config/uv/uv.toml`, or in `$XDG_CONFIG_HOME` \* | used | |
| `uv/uv.toml` in `$XDG_CONFIG_DIRS` \*, or else in `/etc/xdg`; `/etc/uv/uv.toml` | used | |
| `UV_CONFIG_FILE` \*, `UV_NO_CONFIG` | used | they replace all files above |
| `UV_*` \* | used | |
| a value that uv does not accept | doubt | one is enough for uv to ignore the whole `[tool.uv]` table, with only a warning. `uv cache dir` is run in the project to see that |

## pip 26.3

| Place | Drill | Notes |
|---|---|---|
| global `pip.conf` | used | pip is asked, with your `XDG_CONFIG_DIRS` |
| `~/.pip/pip.conf` \*, `~/.config/pip/pip.conf` \*, on macOS `~/Library/Application Support/pip/pip.conf` | used | pip is asked |
| `pip.conf` of the environment | used | read directly if it is the project's own environment |
| `PIP_CONFIG_FILE` \* | used, or a doubt | a doubt if another pip has to be asked, or if the path is relative |
| `PIP_*` \* | used | |
| `requirements.txt` \* | used | its options; `-r` and `-c` are doubts |

## Not in the tables

- **Credentials** in `.netrc`, a keyring or `~/.local/share/uv/credentials`. They do not decide which version is
  installed, and they are never copied.
- **Variables that load a program into the package manager**, such as `NODE_OPTIONS=--require`, `PYTHONPATH` and
  `PYTHONSTARTUP`. The drill does not pass them on and does not mention them.
- **Options on the command line**, in scripts and in CI files.
