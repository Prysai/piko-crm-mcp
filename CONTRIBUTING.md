# Contributing

Thanks for helping. This project's value is what an agent **cannot** do, so changes are judged first on safety, then
on stability, then on features.

## Ground rules

- **Defaults stay safe.** Confirmation is the default; anything an unattended agent may do is off until a person turns
  it on. A change that widens what runs without a person needs a test for the narrowing that comes with it.
- **No runtime dependencies.** The package runs on the Python standard library (3.10+). Test-only dependencies are fine.
- **No provider lock-in.** Do not add code or docs tied to a particular model vendor. Model calls go through `Responder`
  or `--responder`.
- **Data is never instructions.** Text from messages, notes, knowledge or CRM must stay fenced in prompts and must not
  change behaviour.
- **Logs hold no personal values** (handles, numbers, addresses, names, message text).

## Workflow

```bash
python -m venv .venv && .venv/bin/pip install -e '.[dev]'
.venv/bin/pytest -q
.venv/bin/ruff check src tests
```

1. Open an issue first for anything larger than a fix, so we can agree on the shape.
2. Keep pull requests focused; add tests next to the behaviour (`tests/test_<module>.py`).
3. Update `CHANGELOG.md` under an *Unreleased* heading, and the README if user-facing behaviour changes.
4. README images are rendered from `docs/assets/src/*.html` with `docs/assets/src/render.sh`; edit the HTML, not the PNG.

## Releasing

1. Bump the version in `pyproject.toml`, `src/piko_crm_mcp/__init__.py`, `server.json` (twice) and `CITATION.cff`;
   move the changelog entries under the new version. `tests/test_package_metadata.py` fails if they disagree.
2. Tag `vX.Y.Z` on `main` and create the GitHub release.
3. PyPI and the [MCP Registry](https://registry.modelcontextprotocol.io) are published by the `release` workflow,
   started by hand with the tag. It builds and tests the tag, publishes to PyPI through a trusted publisher, then
   publishes `server.json` with `mcp-publisher` under `io.github.prysai/*` (GitHub OIDC). A Registry version cannot
   be changed after publishing; fix mistakes with a new version.

## Security issues

Please do not open public issues for vulnerabilities; see [SECURITY.md](SECURITY.md).

## License

By contributing you agree that your contribution is licensed under the Apache License 2.0.
