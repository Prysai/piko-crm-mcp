# piko-crm-mcp

**Let an AI agent work in your CRM without letting it write behind your back.**

`piko-crm-mcp` is a small [Model Context Protocol](https://modelcontextprotocol.io) server and Python library that
gives agents read and write tools over a CRM, with three guarantees:

1. **Per-session grants.** Each connected agent or device gets its own grant, `read` or `write`. The access it really
   has is the *smaller* of its grant and the member's role, re-checked on every call. A viewer cannot even ask for
   `write`; narrowing a grant or lowering a role takes effect on the next call.
2. **Writes are dry-run before anyone is asked.** A write tool never writes. The server turns the arguments into the
   exact database call, runs it for real inside a `SAVEPOINT`, rolls it back, and only then describes it — so a
   request that would fail (a missing reason for a lost deal, an id of the wrong kind, a stale version) fails *before*
   a person approves it, not after.
3. **A person approves every write, in plain words.** The approval shows one sentence plus a field-by-field
   `from → to` list, with names instead of ids, in English, Simplified or Traditional Chinese. The prepared operation
   is bound to the member, the session and the grant, expires after ten minutes, is checked against the gate again at
   confirmation, and is applied at most once. **There is no `confirm` tool**: a model can propose, it can never approve.

```
agent ──tools/call crm.move_deal──▶ gateway ── gate: member? enabled? this session granted write? role allows?
                                       │
                                       ├─ plan:   arguments → exact Crm call + review text
                                       ├─ dry run: SAVEPOINT → real write → ROLLBACK
                                       └─ store operation (10 min, this session only)
person ◀── elicitation: "Move deal "Gift boxes" from "New" to "Proposal""  ── accept? ──▶ gate again → apply once
```

It is extracted from the CRM connector in [Piko](https://piko.prysai.com), where the same mechanism lets the Piko
apps (iPhone, iPad, Mac, web, browser extension) work in a shared CRM workspace. This repository is the mechanism
plus a small SQLite reference CRM to guard; Piko's product, accounts and hosted service are not part of it.

## Quick start

```bash
pip install git+https://github.com/<owner>/piko-crm-mcp
piko-crm demo --db ~/piko-crm-demo.db       # sample workspace + a write grant for session "demo"
```

`demo` prints the workspace id and the exact `serve` command. Add it to your MCP client's server list (see
[`examples/mcp_client_config.json`](examples/mcp_client_config.json)):

```json
{
  "mcpServers": {
    "piko-crm": {
      "command": "piko-crm",
      "args": ["serve", "--db", "/path/to/piko-crm-demo.db", "--workspace", "<id>", "--user", "me", "--session", "demo"]
    }
  }
}
```

Then ask: *"Which deals are open, and add a task to call Fang Wang back on Friday."*

### How approval reaches you

* **Clients with [elicitation](https://modelcontextprotocol.io/specification/2025-06-18/client/elicitation)** show the
  review as a form inside the client. Only an explicit accept with *Apply this change* ticked writes anything.
* **Other clients** get `status: "awaiting_approval"` with the review and an operation id. Nothing is written until a
  person runs, in a terminal and within ten minutes:

  ```bash
  piko-crm pending --db … --workspace … --user me --session demo
  piko-crm confirm --db … --workspace … --user me --session demo <operationID>
  ```

## Tools

| Tool | Kind | Needs |
| --- | --- | --- |
| `crm.search` | read | per-record visibility |
| `crm.get` | read | per-record visibility |
| `crm.tasks` | read | `view:task` |
| `crm.pipeline` | read | `view:deal` |
| `crm.create_contact` / `crm.update_contact` | write | `create:contact` / `edit:contact` |
| `crm.create_organization` | write | `create:organization` |
| `crm.add_note` | write | `create:note` |
| `crm.add_task` / `crm.update_task` | write | `create:task` / `edit:task` |
| `crm.create_deal` / `crm.update_deal` / `crm.move_deal` | write | `create:deal` / `edit:deal` |

`tools/list` only shows what this connection can use right now: a read grant lists no write tools, and every tool also
needs its module flag. Results are compact — at most 50 rows with `more`/`next` paging, long text cut at 600
characters, and a `names` map that turns the ids a row mentions into display names the caller is allowed to see.
Private notes stay private to their author, through every tool. Each connection is limited to 60 tool calls a minute.

Roles: `owner`, `admin` (everything), `sales` (view, create, edit; may write through agents), `viewer` (view only).

## Using the library

The gateway does not care how it is reached. Put it behind your own HTTP API, a chat UI's approval card, or MCP:

```python
from piko_crm_mcp import Crm, Gateway, Store

crm = Crm(Store("crm.db"))
gw = Gateway(crm)
me = {"id": "alice"}

op = gw.prepare(me, "laptop", space, "crm.move_deal", {"id": deal_id, "stage": "Proposal"}, lang="zh-Hans")
print(op["review"])        # 把商机「Gift boxes」从「New」移到「Proposal」
print(op["changes"])       # [{"field": "stage", "label": "阶段", "from": "New", "to": "Proposal"}]
gw.confirm(me, "laptop", space, op["operationID"])   # only after a person says yes
```

To guard your own data store, keep `gateway.py` and implement the handful of `Crm` methods it calls
(`_member`, `_grant`, `_record`, `create`, `update`, `move`, …) so that writes accept a caller-owned transaction.

## Development

```bash
python -m venv .venv && .venv/bin/pip install -e '.[test]'
.venv/bin/pytest -q
```

No runtime dependencies; Python 3.10+. The MCP server speaks newline-delimited JSON-RPC on stdio and negotiates
protocol versions `2025-11-25`, `2025-06-18` and `2025-03-26`. It has been exercised with the official MCP Python
client, including elicitation.

### What the reference CRM leaves out

The production CRM this comes from also encrypts record bodies at rest, indexes phone numbers and channel handles by
per-workspace HMAC, has custom permission groups, invitations, imports, dashboards and a background-capture tool. None
of that is needed to show the mechanism, so none of it is here. Record bodies in this reference store are plain JSON.

## Related research

From the same team: [PESA](https://piko.prysai.com/research/pesa) — paper, data and scripts.

## License and trademarks

Code: [Apache License 2.0](LICENSE). The names "Piko" and "Prysai" and the Piko logo are not licensed under it; you
may say your project is based on piko-crm-mcp, but please do not present a fork as Piko.

[中文说明](README.zh-CN.md)
