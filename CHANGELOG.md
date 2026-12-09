# Changelog

All notable changes are recorded here. The project follows [Semantic Versioning](https://semver.org/); until 1.0,
minor versions may change the Python API (the CLI and the MCP tool names stay stable where possible).

## [0.6.0] - 2026-12-08

### Added
- MCP protocol `2026-07-28`. Requests that carry `io.modelcontextprotocol/protocolVersion` in `_meta` are served
  without a handshake or session: `server/discover`, capabilities read from each request, `resultType` on every
  result, `ttlMs`/`cacheScope` on lists, `-32022` for an unsupported version and `-32021` when a write needs
  elicitation the client did not declare. `ping` and `logging/setLevel` are gone in this version.
- Approval without server-to-client requests: a confirmed write returns `input_required` with the review card and a
  `requestState`. The state is HMAC-signed with a key that lives only in the server process, bound to the tool, its
  arguments, the user, connection and workspace, and expires in 10 minutes; the stored operation still applies at
  most once. A held red-line write on a delegated connection is asked the same way.
- `server.json` for the official MCP Registry, the `mcp-name` marker in the README, a `piko-crm-mcp` command (same as
  `piko-crm`, so `uvx piko-crm-mcp` works) and a release workflow that runs only when started by hand.

### Changed
- The `initialize` handshake (`2025-11-25`, `2025-06-18`, `2025-03-26`) still works in the same process. A request
  sent before `initialize` without the new `_meta` now gets `-32602` instead of `-32002`.
- README links and images are absolute, so they also work on PyPI.

## [0.5.0] - 2026-12-03

### Fixed
- Same-name customers: a capture can say its conversation is known only by a display name (`threadBy: "name"`,
  `Incoming.conversation_by = "name"`). Such a conversation still adds notes to the person it recorded before, but a
  new phone, e-mail or account for them is held for a person as `unconfirmed`, so a namesake's details never land on
  the wrong customer.
- Account switching: auto-watch keeps seen messages, stopped conversations and held replies per inbox account
  (`AutoWatch(account=...)`, `Adapter.account`, `watch --account`, `cancel --account`). A reply held under one account
  is never sent as another. The hourly reply cap stays per rule, across accounts.

## [0.4.0] - 2026-12-02

### Added
- Full delegation lapses back to confirmation after 90 days unless the connection is renewed
  (`connect --mode delegated --expires-days N`, 1-365). An expired connection gets `crm_delegation_expired`.
- `piko-crm prune` (also run by `digest` and `serve`): logs and undo snapshots older than 90 days are dropped; those
  writes can no longer be undone.
- SQLite runs in WAL mode, so the auto-watch loop and the MCP server can use one database at the same time.
- End-to-end tests of the command line; lint (`ruff`) and Python 3.14 in CI.

### Fixed
- Quick start: clone the repository (the auto-watch demo reads `examples/`), with the real repository URL.
- `piko-crm watch` and `cancel` print a short message instead of a traceback for a missing or invalid file.

### Docs
- `paper/README.md` lists where the paper's v1.0 text differs from the code; the code is authoritative.

## [0.3.0] - 2026-12-01

Full delegation, as specified in appendix A of *Delegation Without Approval* (DOI 10.5281/zenodo.24729210).

### Added
- `connect --mode delegated`: ordinary single-record writes run without a per-write approval. Confirmation stays the
  default; delegation needs a write grant and is opt-in per connection.
- `delegated_ops` before/after snapshots and `piko-crm undo-op`, restoring field by field and keeping a person's later
  edits.
- Limits: 15 writes an hour, more than 4 in 120 s freezes the session for 15 minutes (all configurable per connection).
- Red lines held for a person for seven days: stage moves, deal value changes beyond 20 % or 1,000, secrets in the
  arguments, prompt-block markers.
- `piko-crm digest` (Markdown or JSON).
- Auto-watch hold window (`watch --hold-seconds`): replies wait, are re-checked for secrets and for prices that the
  knowledge and CRM facts do not contain, and can be cancelled with `piko-crm cancel`. Captures wait for dispatch.
- Existing databases gain the new columns on open.
- Project: paper page, citation file, contribution guide, issue templates, README images and their sources.

## [0.2.0] - 2026-11-30

The version the paper's experiments ran against.

### Added
- Auto-watch: `crm.watch_lookup` (account → phone → e-mail, facts only) and `crm.watch_capture` (adds only, never
  edits, undoable, pending for a person when unsure), and a channel- and model-agnostic reference loop.
- Safety floor for card numbers, ID numbers and codes.
- MCP hardening: clients without elicitation see no write tools unless `--cli-approval`; malformed and oversized input;
  no internal details in errors.

## [0.1.0] - 2026-11-30

### Added
- Per-session grants, dry-run-then-confirm writes with plain-words reviews, the stdio MCP server, the reference CRM.

[0.6.0]: https://github.com/Prysai/piko-crm-mcp/compare/v0.5.0...v0.6.0
[0.5.0]: https://github.com/Prysai/piko-crm-mcp/compare/v0.4.0...v0.5.0
[0.4.0]: https://github.com/Prysai/piko-crm-mcp/compare/v0.3.0...v0.4.0
[0.3.0]: https://github.com/Prysai/piko-crm-mcp/compare/v0.2.0...v0.3.0
[0.2.0]: https://github.com/Prysai/piko-crm-mcp/compare/v0.1.0...v0.2.0
[0.1.0]: https://github.com/Prysai/piko-crm-mcp/releases/tag/v0.1.0
