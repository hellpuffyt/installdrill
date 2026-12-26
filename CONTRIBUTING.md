# Contributing

## Set up

You need Python 3.11 or later on macOS or Linux, and the package managers you want to test.

```sh
python3 -m venv .venv
. .venv/bin/activate
pip install -e '.[dev]'
```

The tests for pnpm use versions 9.15.9, 10.33.0 and 11.17.0 from the Corepack cache:

```sh
corepack enable pnpm
corepack prepare pnpm@9.15.9
corepack prepare pnpm@10.33.0
corepack prepare pnpm@11.17.0 --activate
```

The last command also makes 11.17.0 your default. Tests for something that is absent are skipped.

## Check your change

```sh
ruff check . && ruff format --check . && mypy
python tests
```

The full run makes many real installs and takes about six minutes. `python tests
tests/test_units.py` takes a few seconds.

On Linux the tests need permission to create user namespaces. In a container they passed with
`--cap-add SYS_ADMIN --security-opt seccomp=unconfined --security-opt apparmor=unconfined`.
The steps are meant to be the same there, but use `python tests`, not `pytest`, because it first
enters the network namespace that a drill needs.

## Rules

- **Nothing leaves loopback.** The sandbox rules get stricter, not looser.
- **Settings are copied from a list.** Add a setting to the list only if it changes which packages
  arrive, and only if it cannot hold a credential. Any other setting makes "held" impossible, unless
  it is in the list of harmless ones. Add it there only if it cannot change which test package arrives.
- **"Held" has to be earned.** A plain package must arrive under the same settings, and the test
  package must arrive when the protections are off. Otherwise the verdict is "inconclusive".
- **Look at the disk.** A verdict never depends on what a package manager prints.
- **Verify behaviour by running it**, and note the version. Package managers change every month.

[docs/ENGINEERING_JOURNAL.md](docs/ENGINEERING_JOURNAL.md) explains the design.
