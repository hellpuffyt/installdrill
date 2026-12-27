# Engineering journal

Decisions, rejected approaches, bugs and evidence for version 0.1.0, December 2026.

## 1. Is there room for this tool?

Two projects were read on the day the work started, and both were updated that week.

- **fencegap** makes real installs from a local registry and publishes a table of commands and settings
  files. That already answers "does this command obey a cooldown?".
- **supply-chain-hardening** sets up a host and verifies the result, mostly by asking each tool.

A third one, **dependency-cooldown**, appeared on 24 December 2026, while this tool was being reviewed. It
tests npm, pnpm, Yarn and Bun from a local registry, and checks the age of entries in a real lockfile.

None of them installs under a given project's own settings and records what arrived. That is the whole claim of this
tool. Finding ignored cooldowns and checking that settings are active are not new, and the README
says so. fencegap has the parts to add this, so the difference may not last.

## 2. Measuring the cooldown instead of reading it

The first plan was one old and one new version. It gives a wrong answer for pnpm 11: that version has a
built-in limit of one day, so an hour-old package is stopped even if the project's seven-day setting
is in a file that pnpm does not read.

The test package now has versions of 1 hour, 1.5, 3.5, 8, 15, 31 and 400 days, and one at 90 % of
the configured age. The version that arrives shows which limit was really applied. The setting is
still parsed, but only to know what was intended. If it cannot be parsed, the verdict is
"inconclusive".

The lockfile check had the same mistake at first and reported "held" for that pnpm project. It now
tries the hour-old version and then the one at 90 %.

## 3. What "held" needs

An install that fails for any reason looks like protection. Therefore:

1. A plain, old package must install with exit code 0 under the same settings.
2. The test package must arrive when all protections are off. This proves that the package works.

`tampered` has no second control, because integrity checks are not switched off here. It uses the
same command with unchanged bytes, and requires that the changed package was downloaded.
`lookalike` needs neither: one of two versions arrives, and any other outcome is inconclusive.

A test sets an impossible `required-version` for uv. Every install fails, and every check is
"inconclusive".

## 4. A copy made from a list

Copying the settings files and removing credentials was rejected. It fails open: a credential in an
unknown place would be copied. Instead, settings are copied by name from a list, and the environment
of the package manager starts empty. The cost is that a relevant setting that is missing from
the list is not tested. The report names what was left out, and since the review in section 7 no check
ends in "held" if such a setting is not known to be harmless.

A line without `=` in `.npmrc` could be a token that was pasted by itself. Its text is not shown.

pip merges several files in its own order, so the tool asks `pip config list` instead of finding them. It
asks a pip that does not belong to the project, reads only the global and user files from that answer, and
adds the `pip.conf` of the project's own environment.

## 5. The wall

Proxy variables alone are not enough, because a program can ignore them. The sandbox alone is not enough,
because it refuses silently. Both are used: the proxy address leads to a tripwire that notes the
host and refuses, and the sandbox stops everything else.

**The first sandbox rule was wrong.** `(allow network* (local ip "localhost:*"))` looked right, but a
UDP packet to 192.0.2.1 was sent, and a TCP connection timed out instead of being refused. The rule
matched sockets that were not bound yet. Separate rules for bind, inbound and outbound fixed it. Since then the
tool tries to get out before every drill and stops if the refusal does not come.

pnpm is often a Corepack launcher. With a new home directory Corepack downloads pnpm again. The drill
points it at the existing Corepack cache, without network and without permission to write. If the declared version is
absent, pnpm is reported as not tested. Testing another version would answer a different question.

## 6. Things found while running it

- **pnpm 11.17.0 fails late.** `pnpm install --frozen-lockfile` verified the lockfile while it
  downloaded. It ended with `ERR_PNPM_MINIMUM_RELEASE_AGE_VIOLATION` and exit code 1, but in some runs
  the package was already in `node_modules`. This was first reported as "got through". A failed command
  now counts as held, and the report says that files were left.
- **Retries.** npm and pnpm repeat a failed download after 10 and 60 seconds, which ran into the
  drill's time limit. The pauses are shortened to 0.2 seconds for the drill.
- **One unexplained result.** On a heavily loaded machine, one npm drill gave two inconclusive verdicts. The output
  was not kept, and 42 further runs did not show it again. A refused connection is possible, because the
  local server queued only five. The queue is longer now, but the cause is not confirmed.
- **uvx** reads user settings but not project settings, as documented.
- **pnpm 10.33.0** did not apply `minimumReleaseAge` from `pnpm-workspace.yaml` to `pnpm dlx`.

## 7. What four independent reviews found

### First review

The first complete version said "held", with exit code 0, in cases where the real package manager
let the package in. Each case was reproduced with a test that failed on the old code, and then fixed.

- **uv:** `UV_NO_CONFIG` and `UV_CONFIG_FILE` were ignored without a word. The drill now follows
  both. `exclude-newer` of a single index was dropped; it is copied now.
- **`.npmrc` sections:** npm and pnpm ignore everything below a line such as `[install]`. The drill
  dropped only that line and applied the rest.
- **Minutes meant as days:** `minimumReleaseAge: 7` is seven minutes in pnpm. An hour-old version was
  installed, obeyed that limit, and was reported as "held". An hour-old version is now never "held", and
  the report shows the cooldown in its own unit.
- **`trustLockfile`** of pnpm 11 was missing from the list.
- **The general cause** was that a setting could be left out and the check could still pass. Now
  every such setting blocks "held", unless it is in a list of harmless ones. An unknown setting is not
  harmless. The cost is more inconclusive results, for example for every project with a `.pnpmfile.cjs`.
- **The list of harmless settings** was then checked, name by name, against the documentation of npm, pnpm, uv
  and pip. Eight names were removed, because they were not documented or could change the resolution or the
  layout. Four variables that `npm run` and `uv run` set by themselves are not documented; a test copies them into a
  drill, and the settings still hold. For the others the reason is the documented purpose, not a test.
- **Hidden names:** every name that looked like a credential was first taken as harmless. Now only the
  credential names in the documentation are, and the report always says that something was hidden.

Also fixed: YAML files that are indented as a whole or written on one line lost their settings; a private
default registry gave a false alarm in `lookalike`; a comment after a value in `.npmrc` was not
understood; a scope name could put control characters into the report; a closed terminal left files
behind; the Python half of a mixed project was not mentioned; and the project's own pip could read the
real home directory while it was asked for its settings.

### Second review

It found the same class of mistake again. The first fix had made a doubt of every setting that was
*recognised* and left out. Text that was not recognised at all was still skipped, and so were files in
other places. The rule is now the other way round: what is not positively understood is a doubt.

- **Python modules of the project could run on Linux.** The restart used `python -m`, which looks for modules in
  the current directory first. It now uses `-P`. The test simulates the restart on macOS.
- **Settings that lead to other settings:** `userconfig`, `globalconfig` and `prefix` in `.npmrc` were in
  the list of harmless names.
- **requirements.txt:** `-rbase.txt`, `${VARIABLE}`, continued lines, a UTF-8 mark and UTF-16 were
  skipped. Tests also found two options on one line, which pip accepts, and shortened option names.
- **Workspaces and parent directories** can replace the settings of the drilled directory.
- **pip:** the `pip.conf` of the project's environment hid the user's file, and an unrelated active
  environment was included. pip merges `only-binary` and `no-binary` in an order that depends on the file,
  so both together are a doubt.
- **Registry variables:** npm 11 reads `npm_config_registry` and pnpm 11 reads `pnpm_config_registry`. Each was
  accepted for both.
- **A pasted token before a `=`** was printed as the name of a setting.
- **Smaller:** Poetry and PDM tables and `devEngines` were not noticed; a named check that does not apply gave
  exit code 0; a `node_modules/.bin` above the project was trusted to read the real home directory;
  control characters in a version were printed.

`tests/test_against_real_installs.py` is the answer to the class. It runs the real package manager in the
same unchanged project, against the loopback registry, and compares.

### Third review

It also ran the tool on Linux for the first time, and found the same class of mistake a third time.

- **Blocked namespaces on Linux** (the default in containers and on Ubuntu 24.04) ended with exit code 1, which means
  "something got through". `unshare` replaced the tool, so its exit code became the tool's. It is now tried first.
- **A private registry without publish times.** npm 11 and pnpm 11 then let an hour-old version in, but the drill's
  registry always sent the times. The age checks now run a second time without them.
- **Blame for settings that the drill had left out.** A protection in the root of a workspace was
  reported as "got through". A doubt now makes that inconclusive as well. The cost: a drill with a doubt has no
  verdict at all, only a description of what arrived.
- **`auth.ini`, `package.yaml` and `package.json5`** of pnpm were not read and not mentioned.
- **Dates without a time.** uv includes the whole local day, pip starts at local midnight, npm starts at
  midnight UTC. This was measured with versions published around those hours.
- **Smaller:** a scope that is meant to be public was called a look-alike; of a setting written twice, the first
  counted; two quick signals left the temporary directory; a program left behind could hold up the drill.

Because finding single places one by one had failed twice, the places were then listed by recording what the package
managers open ([the table](SETTINGS_SOURCES.md)). That showed more that nobody had reported:

- One value of a wrong type makes uv ignore the whole `[tool.uv]` table with only a warning. The drill copied the
  other values and said "held". It even repaired one such mistake, a date without quotes.
- `PREFIX` moves the global `npmrc`, and `/etc/xdg` is a default place for uv.
- Corepack takes the version of pnpm from a `package.json` above the project.
- pnpm looks for three other spellings of `pnpm-workspace.yaml`, and for a `.pnpmfile.cjs` in the home directory.

On the version before these changes, 11 of the 43 tests in `tests/test_sources.py` fail.

### Fourth review

- **A settings file under a name that means another place.** `npm_config_globalconfig=./g` is relative to the
  project, and npm was asked from an empty directory. `npm_config_userconfig='${HOME}/u'` was not expanded. Both files
  were then "empty", and the drill said "held". Names that depend on the directory or on a variable are now doubts.
  The same mistake was then found in `PREFIX`, in a `prefix` of the user's `.npmrc`, and in relative `XDG_*` variables.
- **pnpm 12** ended as inconclusive, and the report blamed the settings. It creates
  `/tmp/pnpm-store-operation-locks-<uid>` whatever `TMPDIR` says, which the sandbox refuses. The sandbox stays as it is;
  pnpm 12 is refused before any install.
- **Common pnpm settings made most real projects inconclusive.** Six were tried one by one and are now known to be
  harmless ([how](SETTINGS_SOURCES.md)). `lockfile` was expected to weaken the check of changed bytes. It does not, but pnpm
  11 has no locked install without it, so it is copied.
- **A time limit in the run without publish times** counted as "held". It is now inconclusive.

`test_the_comparison_can_fail` plants the first fault again: the drill then says "held" while the real install lets the
package in.

## 8. Evidence that the safety tests can fail

`test_the_credential_test_can_fail` adds a planted credential to the clean copy. The same search
that must find nothing then finds it on disk and in a request.

For the fallback tests, the real npm, pnpm, uv and pip are started with the public registry's address.
Each is caught, and the host is named. Another test uses a program that ignores the proxy. The sandbox refuses
it, and no check passes.

## 9. Not done

- **Linux outside a container**, on x86-64, or as an ordinary user whose system allows namespaces.
- `npm install -g`, Yarn, Bun and Deno.
- npm 12 and newer pnpm versions.

## 10. Test runs, 25 December 2026

With npm 11.17.0, pnpm 9.15.9, 10.33.0 and 11.17.0, uv 0.12.15 and pip 26.3. The tests ran in parts, one after
the other, on a busy machine; `-k` selected the parts, and together they contain each test once.

```text
                                    macOS 27.0.1          Linux container
tests/test_against_real_installs.py
  must not hold: pnpm, uv            7 passed in 41.85s    7 passed in 34.98s
  must not hold: pip                 8 passed in 60.38s    8 passed in 45.76s
  must not hold: npm                 5 passed in 39.00s    5 passed in 64.06s
  must hold                         12 passed in 62.54s   12 passed in 90.17s
  the rest                          14 passed in 96.16s   14 passed in 55.97s *
tests/test_installs.py
  pnpm                               6 passed in 62.01s    6 passed in 58.45s
  npm                                7 passed in 46.67s    7 passed in 45.24s
  uv and pip                        16 passed in 54.39s   16 passed in 44.21s
tests/test_safety.py
  fallback and others                4 passed in 28.62s    4 passed in 25.37s *
  the rest                          21 passed in 52.70s   20 passed, 1 skipped in 50.05s *
tests/test_sources.py               43 passed in 66.05s   43 passed in 52.27s *
tests/test_units.py                 69 passed in 4.93s    69 passed in 2.72s
```

That is 212 passed on macOS; 211 passed and 1 skipped on Linux. The skipped test is about writes outside the temporary
directory, which the sandbox stops only on macOS.

The Linux parts with a star ran on `ebe1600`, everything else on `d15f054`. The two differ only in one helper of
`test_against_real_installs.py` and in CONTRIBUTING. The three macOS tests that use the helper were repeated on
`ebe1600` and passed.

**The starred parts had failed at first**, with 23 failures from two causes in the setup:

- 22: the default version of pnpm in the container was not in the Corepack cache. Every drill of pnpm without a named
  version was reported as "not tested". `corepack prepare pnpm@11.17.0 --activate` was missing in CONTRIBUTING.
- 1: a test took the pip of the base Python, which is 25.0.1 in that image. It let an hour-old version in although
  `uploaded-prior-to` was in `pip.conf`, and the drill said so. The test now uses the pip on the `PATH`.

**The container** was `python:3.12-slim` (Debian, arm64) with Python 3.12, as root, with `SYS_ADMIN` and without the seccomp
and AppArmor profiles. In the same image with default rights, as an ordinary user, `installdrill examples/npm` stopped
with exit code 2 and the reason. The four examples had the same exit codes as on macOS: 1, 0, 1 and 1.

**On `86932dc`, the version before the third review,** these new tests fail: 6 of units, 6 of safety, 11 of sources and
14 comparisons with real installs.

`tools/matrix.py` ran on `d15f054`, on macOS. Its 15 rows are equal to those in the README. The commands of the README
were run in a fresh clone of `ebe1600`.

## 11. Licences

There are no runtime dependencies. For development: ruff, mypy and pytest, all MIT.
