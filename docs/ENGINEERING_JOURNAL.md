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

## 7. What two independent reviews found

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

## 8. Evidence that the safety tests can fail

`test_the_credential_test_can_fail` adds a planted credential to the clean copy. The same search
that must find nothing then finds it on disk and in a request.

For the fallback tests, the real npm, pnpm, uv and pip are started with the public registry's address.
Each is caught, and the host is named. Another test uses a program that ignores the proxy. The sandbox refuses
it, and no check passes.

## 9. Not done

- **Linux has not been run.** The namespace code is there and must pass the same proof before a
  drill. CI will be the first real run.
- `npm install -g`, Yarn, Bun and Deno.
- npm 12 and newer pnpm versions.

## 10. Test runs, 24 December 2026, macOS 27.0.1

All 142 tests passed, with npm 11.17.0, pnpm 9.15.9, 10.33.0 and 11.17.0, uv 0.12.15 and pip 26.3. None was
skipped. They ran in parts, two at a time, on a busy machine; `-k` selected the parts, and together they contain each
test once. The part marked with a star ran on version `bf29cca`, the others on `8992431`. The only difference between the
two is one expectation in a test of the starred part. Later commits change only documents.

```text
$ python tests -q tests/test_against_real_installs.py
npm                       8 passed in 36.91s
pnpm, registry variables  6 passed in 20.40s
pip                       9 passed in 39.77s
uv, environments          6 passed in 28.50s
$ python tests -q tests/test_installs.py
npm                       7 passed in 31.45s
pnpm                      6 passed in 47.62s
uv and pip *             16 passed in 57.99s
$ python tests -q tests/test_safety.py
fallback and others       4 passed in 24.75s
the rest                 17 passed in 40.76s
$ python tests -q tests/test_units.py
                         63 passed in 2.37s
```

The first run of these parts was not clean. pip printed a warning about its cache, the new rule took that for an
unknown setting, and every pip check became inconclusive. pip is now asked without its cache.

On `5af6136`, the version before the second review, 19 of the 29 tests in `test_against_real_installs.py` fail: 15
settings that a real install does not obey, two about pip environments and two about registry variables.

`tools/matrix.py` ran on `8992431`. Its 15 rows are equal to those in the README.

## 11. Licences

There are no runtime dependencies. For development: ruff, mypy and pytest, all MIT.
