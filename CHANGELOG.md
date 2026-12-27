# Changelog

The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and versions
follow [Semantic Versioning](https://semver.org/).

## [0.1.0] - 2026-12-27

### Added

- Real installs with npm, pnpm, uv and pip from a loopback registry, under a clean copy of a
  project's own settings.
- Seven checks: new version, new version of a dependency, new version in a lockfile, one-off run,
  install script, changed bytes, and a private name that also exists on the public registry.
- A sandbox that keeps every install on loopback, and a tripwire that names the outside hosts a
  package manager asks for.
- A setting that is left out or not understood, and may weaken a protection, makes a check inconclusive,
  never "held" or "got through".
- pnpm 12 is reported as not supported yet, and no install is tried with it.
- Text and JSON reports, and exit codes for CI. In a terminal the verdicts are colored; `NO_COLOR` turns that off.
