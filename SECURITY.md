# Security

## Threat model

piko-crm-mcp assumes the **model is not trusted** and the **messages it reads are hostile**. The person who runs the
CLI and owns the database file is trusted.

| Threat | Mitigation |
| --- | --- |
| A model writes without the person knowing | Confirmed writes need an elicitation answer from the person; no tool approves anything. Clients without elicitation get no write tools unless `--cli-approval` is set. Under MCP 2026-07-28 the answer comes back with a `requestState` that is HMAC-signed with a per-process key, bound to the tool, arguments, user, connection and workspace, valid for 10 minutes, and tied to a stored operation that applies once; an edited, foreign, replayed or expired state writes nothing. |
| A model approves its own write through the shell | `--cli-approval` is off by default; only enable it for agents that cannot run commands. |
| An approval is reused, replayed or used by another device | Operations are bound to member, session and grant, expire after 10 minutes, are used once, and are re-checked against the current grant, role and workspace state. |
| Access outlives a change of mind | Revoking a grant deletes its pending operations; lowering a role or pausing a workspace takes effect on the next call. |
| Prompt injection from a customer message, a note or the knowledge base | The owner's rules come first; every data block is fenced and cannot close itself or open a rules block; each reply sees one message only; CRM text is facts only. |
| Secrets in chat | Incoming card/ID numbers and codes are handed off unanswered; drafts mentioning secrets are not sent; such text is never stored. |
| An agent floods a channel or the CRM | Per-connection call limits, per-rule reply limits, per-connection capture limits. |
| A delegated agent runs away | One record per call, hourly cap, burst freeze; red-line writes held for a person; every write snapshotted and undoable field by field without overwriting a person's later edits; `disconnect` cancels everything waiting; delegation lapses after 90 days unless renewed. |
| A wrong price or promise goes out | Optional hold window re-checks each reply for secrets and for prices absent from the knowledge and CRM facts, and lets a person cancel it. |
| Auto-watch corrupts CRM | Capture only adds, fills empty fields and notes; ambiguous cases wait for a person; every capture can be undone. |
| Two customers share a display name | A conversation known only by a name may add notes to the person it recorded, but new contact details for them wait for a person. |
| One inbox account's work leaks into another | Auto-watch state (seen messages, stopped conversations, held replies) is kept per inbox account. |
| A lookup leaks data | Lookups return only what the member's role may see, never private notes, and logs hold no handles, numbers or names. |

Out of scope: an attacker who can read or write the SQLite file or run the CLI as you. Record bodies are stored as
plain JSON in this reference implementation; use disk encryption or swap in an encrypted store for real data.

## Reporting

Please report vulnerabilities privately through GitHub's *Report a vulnerability* (Security tab) rather than in a
public issue.
