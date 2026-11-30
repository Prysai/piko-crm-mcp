# piko-crm-mcp

**CRM + MCP + auto-watch: let an AI agent answer your inbox and keep your CRM up to date, without ever letting it act
behind your back.**

Three parts that close one loop:

```
             ┌──────────── crm.watch_lookup ────────────┐
             │   who is this? facts, labelled as data    ▼
   inbox ─▶ auto-watch ──── reply from YOUR written rules ──▶ inbox
             │                                           ▲
             └──────────── crm.watch_capture ───────────┘
                 record the person: only adds, never edits, undoable
                                   │
                                  CRM  ◀── MCP ──▶  any agent (search, pipeline, tasks; writes confirmed by a person)
```

* **CRM** — a small SQLite reference CRM: workspaces, roles, contacts with channel accounts, organizations, deals in
  stages, tasks, notes (private or marked for auto-watch).
* **MCP** — a standard Model Context Protocol server (stdio, no dependencies). Every agent connection has its own grant;
  every write is dry-run, explained in plain words, and approved by a person.
* **Auto-watch** — a channel- and model-agnostic loop that reads new messages, looks the person up in CRM, drafts a
  reply strictly from the owner's written rules, and records the person back into CRM.

It is extracted from [Piko](https://piko.prysai.com), where the same mechanism connects the Piko apps' auto-watch to a
shared CRM. This repository is the mechanism and a reference implementation; Piko's apps, accounts and hosted
service are not part of it.

## Safety model

The point of this project is what an agent **cannot** do.

| | Guarantee | Where |
| --- | --- | --- |
| Access | Each agent/device connection has its own grant (`read`/`write`, plus `watch` and `capture` for auto-watch). Effective access is the smaller of grant and role, re-checked on every call. | `gateway.py`, `crm.py` |
| Confirmed writes | A write tool never writes. It is planned, **executed for real inside a SAVEPOINT and rolled back** (so it fails now, not after approval), described field by field, stored for 10 minutes for that session only, re-checked and applied at most once after a person accepts. There is no `confirm` tool. | `gateway.py` |
| Approval channel | Approval goes to the person through MCP *elicitation*. Clients without elicitation do not see write tools at all (unless you opt in to terminal approval). | `mcp_server.py` |
| Auto-watch lookup | Off until the workspace enables it *and* the connection has `watch`. Matches by account → phone → e-mail; by name only if both workspace and rule allow; ambiguous → nobody. Returns facts only, no private notes; logs no handles, numbers or names. | `watch.py` |
| Auto-watch capture | Off until the workspace enables it *and* the connection has `capture`. Only creates a contact/inquiry, fills **empty** account/phone/e-mail, adds one note. Never edits or deletes, never matches by name. Unsure cases wait for a person. Every capture is undoable; a person you deleted is never recreated. 120 an hour per connection. | `watch.py` |
| Prompt order | Fixed: safety floor → the owner's rules → fenced *data* (knowledge, CRM facts, the one incoming message). Data cannot close its block or open a rules block. Each reply sees only the newest message, no history. | `autowatch.py` |
| Secrets | Incoming messages with card numbers, ID numbers or codes go to a person unanswered. Drafts that contain them, or mention passwords/codes/card details at all, are not sent. Quotes and summaries holding them are never stored. | `safety.py`, `autowatch.py` |
| Rate limits | 60 tool calls/minute per connection; auto-watch 30 replies/hour per rule (configurable up to 120) and a minimum gap per conversation. Over the limit, messages wait. | `gateway.py`, `autowatch.py` |
| Hand-off | Per message; the next message in that conversation is answered normally. A person can stop a conversation for good. | `autowatch.py` |
| Dry run | The auto-watch loop only drafts until you pass `--send`; a dry run writes nothing to CRM. | `autowatch.py` |

See [SECURITY.md](SECURITY.md) for the threat model and how to report a problem.

## Quick start

```bash
pip install git+https://github.com/<owner>/piko-crm-mcp
piko-crm demo --db ~/piko-crm-demo.db
```

`demo` creates a sample workspace with auto-watch enabled and two connections: `demo` (an agent with confirmed writes)
and `watcher` (auto-watch with lookup and capture). It prints the commands to run.

**Connect an agent over MCP** — add the printed `serve` command to your MCP client's server list
(see [`examples/mcp_client_config.json`](examples/mcp_client_config.json)), then ask: *"Which deals are open? Add a task
to call Fang Wang back on Friday."* The task is only written after you accept the approval the client shows you.

**Try auto-watch** — run the printed `watch` command. It reads [`examples/inbox.jsonl`](examples/inbox.jsonl), answers
from [`examples/rule.json`](examples/rule.json) with a knowledge-only demo responder, and prints drafts (dry run):

```
{"conversation": "tg:wang", "draft": "Green tea gift box: 128 CNY, in stock."}
{"conversation": "tg:new", "draft": "Orders ship every Monday and Thursday from Hangzhou."}
{"handoff": "tg:code", "reason": "sensitive"}
```

Add `--send` to send and record into CRM, then review what auto-watch recorded:

```bash
piko-crm captures --db … --workspace … --user me            # created / merged / pending
piko-crm resolve  --db … --workspace … --user me <id> merge --contact <contactID>
piko-crm undo     --db … --workspace … --user me <id>
```

### Bring your own channel and model

The loop is two small interfaces:

```python
from piko_crm_mcp.autowatch import Adapter, AutoWatch, CrmLink, Incoming, Responder, Rule

class MyInbox(Adapter):
    def poll(self): ...                     # → [Incoming(conversation, channel, messages, handle, name)]
    def send(self, conversation, text): ... # → True only when the reply is verified as sent

class MyModel(Responder):
    def respond(self, prompt): ...          # prompt["system"], prompt["text"] → {"reply", "handoff", "crm"}
```

Or keep it out of process: `--responder "your-command"` runs any program with the prompt as JSON on stdin and reads
the draft JSON from stdout, so this package depends on no model provider.

## MCP tools

| Tool | Kind | Shown when |
| --- | --- | --- |
| `crm.search`, `crm.get`, `crm.tasks`, `crm.pipeline` | read | the role may view that module |
| `crm.create_contact`, `crm.update_contact`, `crm.create_organization`, `crm.add_note`, `crm.add_task`, `crm.update_task`, `crm.create_deal`, `crm.update_deal`, `crm.move_deal` | confirmed write | write grant, role allows it, and the client can ask a person |
| `crm.watch_lookup` | read | `watch` grant and workspace `watchAccess` |
| `crm.watch_capture` | narrow direct write | `capture` grant and workspace `watchCapture` |

Results are compact (≤ 50 rows with paging, long text cut, ids mapped to names the caller may see). Approval texts
come in English, Simplified and Traditional Chinese.

## Using the library directly

```python
from piko_crm_mcp import Crm, Gateway, Store

crm = Crm(Store("crm.db")); gw = Gateway(crm); me = {"id": "alice"}
op = gw.prepare(me, "laptop", space, "crm.move_deal", {"id": deal_id, "stage": "Proposal"}, lang="zh-Hans")
print(op["review"])     # 把商机「Gift boxes」从「New」移到「Proposal」
gw.confirm(me, "laptop", space, op["operationID"])     # only after a person says yes
```

To guard your own data store, keep `gateway.py` / `watch.py` and implement the `Crm` methods they call so that writes
accept a caller-owned transaction.

## Development

```bash
python -m venv .venv && .venv/bin/pip install -e '.[test]'
.venv/bin/pytest -q
```

Python 3.10+, no runtime dependencies. The MCP server negotiates protocol versions `2025-11-25`, `2025-06-18` and
`2025-03-26` and has been exercised with the official MCP Python client, including elicitation.

**Not included** (present in the production system this comes from): encryption of record bodies at rest, keyed
hashing of phone numbers and handles, custom permission groups, invitations, imports, dashboards, and the channel
readers that drive real messaging sites. Record bodies in the reference store are plain JSON: protect the database
file accordingly.

## Related research

From the same team: [PESA](https://piko.prysai.com/research/pesa) — paper, data and scripts.

## License and trademarks

Code: [Apache License 2.0](LICENSE). The names "Piko" and "Prysai" and the Piko logo are not licensed under it; you
may say your project is based on piko-crm-mcp, but please do not present a fork as Piko.

[中文说明](README.zh-CN.md)
