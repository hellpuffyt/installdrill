# Engineering journal

Decisions, rejected approaches, bugs and evidence for version 0.1.0, December 2026.

## 1. Is there room for this tool?

Two projects were read on the day the work started, and both were updated that week.

- **fencegap** makes real installs from a local registry and publishes a table of commands and settings
  files. That already answers "does this command obey a cooldown?".
- **supply-chain-hardening** sets up a host and verifies the result. Its verifier does not install
  from a registry, by design.

Neither installs under a given project's own settings and records what arrived. That is the whole claim of this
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
the list is not tested. The report names what was left out.

A line without `=` in `.npmrc` could be a token that was pasted by itself. Its text is not shown.

pip merges several files in its own order, so the tool asks `pip config list` instead of finding them.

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

## 7. Evidence that the safety tests can fail

`test_the_credential_test_can_fail` adds a planted credential to the clean copy. The same search
that must find nothing then finds it on disk and in a request.

For the fallback tests, the real npm, pnpm, uv and pip are started with the public registry's address.
Each is caught, and the host is named. Another test uses a program that ignores the proxy. The sandbox refuses
it, and no check passes.

## 8. Not done

- **Linux has not been run.** The namespace code is there and must pass the same proof before a
  drill. CI will be the first real run.
- `npm install -g`, Yarn, Bun and Deno.
- npm 12 and newer pnpm versions.

## 9. Test runs, 23 December 2026, macOS 27.0.1

There are 49 tests. **The last version has not had a complete run in one piece yet.**

| Version | What ran | Result |
|---|---|---|
| before the second lockfile step and the Linux code (48 tests) | everything | `48 passed in 108.45s` |
| `62878e4` | in five parts | 46 passed; the three tests for pnpm 10 and 11 were cut off by a time limit on a busy machine |
| `d291d9b` | everything, stopped after 178 seconds on a busy machine | 25 passed, none failed, 24 not reached |

The 25 include all 16 install tests, the credential tests and the sandbox tests. The 24 that were not
reached had passed at `62878e4`. The code between the two versions differs in the server's queue length, the
pauses between retries and the choice of the error line that is shown.

## 10. Licences

There are no runtime dependencies. For development: ruff, mypy and pytest, all MIT.
