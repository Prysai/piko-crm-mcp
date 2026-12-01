# Delegation Without Approval

[![DOI](https://zenodo.org/badge/DOI/10.5281/zenodo.24729210.svg)](https://doi.org/10.5281/zenodo.24729210)

<img src="cover.png" alt="Delegation Without Approval: Piko Research technical report 2026-03" width="720">

**Replacing per-action confirmation with reversibility in personal AI agents.**
Ruiming Zhao · Prysai Lab · Piko Research report PIKO-RESEARCH-2026-03 · v1.0, 2026-12-01 · CC BY 4.0

This repository is the open-source reference implementation the paper describes (section 8 and appendix A). The paper
itself, its data and its reproduction scripts are archived on Zenodo, which is the canonical, versioned copy:

| | |
| --- | --- |
| Paper (English, 23 pp.) | [delegation-without-approval.en.pdf](https://zenodo.org/records/24729210/files/delegation-without-approval.en.pdf) |
| 论文（简体中文） | [delegation-without-approval.zh-Hans.pdf](https://zenodo.org/records/24729210/files/delegation-without-approval.zh-Hans.pdf) |
| 論文（繁體中文） | [delegation-without-approval.zh-Hant.pdf](https://zenodo.org/records/24729210/files/delegation-without-approval.zh-Hant.pdf) |
| Data and reproduction scripts | [data.zip](https://zenodo.org/records/24729210/files/data.zip) |
| Record | https://doi.org/10.5281/zenodo.24729210 |

## In one paragraph

People want to hand routine work to an agent without being interrupted every ten minutes, and they fear its mistakes.
Per-action approval protects the system on paper but not in practice: after dozens of prompts a day, people click
through. The paper proposes **Reversible Full Delegation (RFD)**. Instead of asking before each action, it makes each
mistake cheap, through four mechanisms: (1) snapshot-backed undo and a delayed send window, (2) single-record writes with hourly caps and a
burst circuit breaker, (3) deterministic red lines that go to a person, and (4) a daily digest with one-step undo. It
measures systems by irreversible damage per 1,000 actions and daily human oversight time. In DelegationBench v1.0,
fatigued confirmation leaked 131 irreversible failures per 1,000 actions at 6.40 min/day; RFD leaked 12–16 at
2.54 min/day.

## Where the paper lives in this code

| Paper | Code |
| --- | --- |
| Confirmation as the safe default (sec. 8, FAQ) | `gateway.py` `prepare` / `confirm`, `mcp_server.py` elicitation |
| Pillar 1: snapshots and undo (`delegated_ops`, `undo-op`) | `delegation.py` `execute`, `undo_op` |
| Pillar 1: delayed send window (`--hold-seconds`) | `autowatch.py` `_enqueue`, `flush`, `cancel` |
| Pillar 2: one record, 15 writes/hour, 4 in 120 s freeze | `delegation.py` `_limit`, `crm.py` `LIMITS` |
| Pillar 3: red lines to a person | `delegation.py` `_red_line`, `safety.py`, `watch.py` pending captures |
| Pillar 4: daily digest | `delegation.py` `digest`, `piko-crm digest` |
| Appendix A: connection modes and limits | `crm.py` `connect(mode=…, limits=…)`, `piko-crm connect --mode delegated` |

The paper's experiments ran against v0.2.0 of this repository (tag `v0.2.0`, 62 tests). Appendix A (the full
delegation mode) is implemented from v0.3.0.


## Paper v1.0 and the code

Where the paper (v1.0 on Zenodo) and this repository differ, **the code is authoritative**; a corrected paper revision
is in preparation.

| Paper v1.0 says | The code does |
| --- | --- |
| 30 replies an hour *per session* | 30 replies an hour **per watch rule** (`Rule.replies_per_hour`, at most 120), plus a 20 s gap per conversation |
| `--hold-seconds` is a `connect` option | The send hold belongs to the auto-watch loop: `piko-crm watch --hold-seconds 180`. `connect` takes `--max-writes-hour`, `--burst-max`, `--burst-window`, `--freeze`, `--deal-delta-pct`, `--deal-delta-abs` |
| Held replies live in `delegated_ops` and `undo-op` cancels them | Held replies live in the auto-watch outbox (`watch_outbox`); a person cancels one with `piko-crm cancel --db … --rule … <id>`. `undo-op` reverses one committed CRM write |
| One click in the digest restores everything | The digest lists one `undo-op` command per write; each undoes one operation |
| Delete and bulk tools are parked for a person | There are no delete or bulk tools at all; red lines are stage moves, large deal value changes, secrets and injection markers |
| The checks run in `Gateway.prepare` | They run in `Delegation.execute` (`delegation.py`); `prepare` stays the confirm-mode path |
| A session freezes "after 4 writes in 120 s" | Four writes in 120 s are allowed; the fifth is held and freezes the session for 15 minutes |
## Cite

```bibtex
@techreport{zhao2026delegation,
  author       = {Zhao, Ruiming},
  title        = {Delegation Without Approval: Replacing Per-Action Confirmation with Reversibility in Personal AI Agents},
  institution  = {Prysai Lab},
  series       = {Piko Research},
  number       = {PIKO-RESEARCH-2026-03},
  year         = {2026},
  month        = {12},
  doi          = {10.5281/zenodo.24729210},
  note         = {Version 1.0, 2026-12-01}
}
```

GitHub's *Cite this repository* button reads [`CITATION.cff`](../CITATION.cff).

## Related

[PESA](https://piko.prysai.com/research/pesa): the earlier Piko report that set the default approval gate this paper
builds on.
