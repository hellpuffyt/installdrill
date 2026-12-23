## What changes and why

## Checks

- [ ] `ruff check . && ruff format --check . && mypy && python tests` passes
- [ ] A verdict of "held" still needs both controls: a plain package arrives, and the test works without settings
- [ ] Nothing new can leave loopback, write outside the temporary directory, or copy a setting that is not on the list
