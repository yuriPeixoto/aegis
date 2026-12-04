# SLA

Two clocks per ticket, both in business hours, and escalation rules that act on them. Decisions in
[ADR-016](adr/016-sla-events-and-escalation-episodes.md).

## Configuration

**`business_hours_config`** (singleton, id = 1): working days, start and end, lunch break, timezone
(Settings → SLA).

**`sla_policies`**, one row per priority:

| Column | Meaning |
|---|---|
| `resolution_hours` | Business hours from the start of the resolution clock to the deadline |
| `first_response_hours` | Business hours from creation to the team's first public reply. Null: no first response clock for that priority |

`PATCH /v1/settings/sla/policies/{priority}` with `resolution_hours` and, optionally, `first_response_hours`
(left out: kept; `null`: cleared).

**`sla_holidays`**: days that do not count.

Deadlines count only business hours: an urgent ticket opened at 16:30 on a Friday with a 6 h target is due on
Monday morning.

## Resolution clock

| Status change | Effect |
|---|---|
| `open → in_progress` | Starts; `sla_due_at` from the priority's `resolution_hours` |
| `in_progress → pending_closure` | Pauses (`sla_paused_since`): the team is waiting on the client |
| `pending_closure → in_progress` | Resumes; the deadline moves by the business hours that were left when it paused |
| `→ resolved / closed / cancelled` | Stops; `resolved_at` |
| merged into another ticket | Stops and clears the deadline (the work goes on in the target) |

**Alert sources** (`sources.kind = 'alert'`, [alert-ingest.md](alert-ingest.md)) start the clock at creation.

An admin can move the deadline: `PATCH /v1/tickets/{id}/sla` with `due_at` and an optional `reason`.

## First response clock

- Set at creation, for **client tickets of a system source** only: alerts have no one to reply to, and internal
  tickets (`AEGIS-…`) are the team's own. `first_response_due_at` = creation + `first_response_hours`.
- Stops at the **first public message by an agent** (`direction = outbound`, not internal, with an author user:
  a reply or a canned reply). Automatic messages (auto-close, escalation) do not count. `first_response_at` is
  recorded on every ticket, with or without a deadline.
- The priority at creation sets the target; a later priority change does not move it.

## SLA events

`sla_events` is the append-only history of both clocks, written in the same transaction as the change:

| `kind` | When | `due_at` | `payload` |
|---|---|---|---|
| `started` | Resolution clock starts | New deadline | `priority`, `resolution_hours` |
| `paused` / `resumed` | Waiting on the client / back to work | Deadline in force | — |
| `stopped` | Terminal status, or merge | Deadline in force | `status`, `met` |
| `due_overridden` | Admin moved the deadline | New deadline | `previous_due_at`, `changed_by`, `reason` |
| `breached` | Resolution deadline passed | That deadline | `detected_at` |
| `first_response` | First public agent reply | First response deadline | `met` (when there is a deadline) |
| `first_response_breached` | First response deadline passed without a reply | That deadline | `detected_at` |

- `met` on `stopped` is false when the clock ran past the deadline. A ticket closed while paused counts as stopped
  when the pause began.
- A breach is recorded once per ticket, kind and deadline. Its `occurred_at` is the deadline itself. The
  `sla_breach` job of the aegis-worker looks for passed deadlines every 5 minutes; a late finish or a late first
  reply records its own at once.
- Tickets that existed before 1.11.0 have no history of their own: `first_response_at` was filled from the
  earliest public agent message, and their first `breached` (if overdue) comes from the first job run.

## `sla_status` (API)

| Value | Condition |
|---|---|
| `null` | No `sla_due_at` |
| `on_time` | Running, more than 20% of the time left |
| `at_risk` | Running, 20% or less left |
| `paused` | Waiting on the client |
| `overdue` | Past the deadline, not paused |
| `met` | Terminal status (whether it was on time is in the `stopped` event) |

## Escalation

Rules (Settings → Escalation) match active tickets by priority and status and fire on a trigger:
`no_update` (no real activity for N hours), `unassigned_time`, `sla_at_risk`, `sla_breach`. The action is a note
mentioning admins or senior agents, a reassignment, a tag or a priority bump. The `escalation` job runs every
30 minutes.

- **Once per state.** The state is what the rule matched: the last real activity, the last assignment, or the
  deadline. The rule acts once for it and records it in `ticket_escalations.state_key`. While the ticket stays in
  that state it is *stalled*, and the rule does not act again. Real activity, an assignment or a new deadline is
  a new state; the rule may act again, but not sooner than its cooldown after the last time.
- The note is new for each state, says why ("no update since…", "SLA due…"), and the people it mentions get it
  in the bell. The note of an earlier state stays where it is.
- Escalation's own notes and `escalation_*` events are not activity.
- `include_internal`: whether the rule looks at internal tickets. Off for `no_update` rules by default.
- SLA rules skip tickets paused while waiting on the client.

**Stalled tickets**: `GET /v1/escalation/stalled`, or `GET /v1/tickets?stalled=true` (stalled longest first, with
`stalled_since`). The inbox shows them at `/?stalled=1`. Every Monday at 08:00 the `stalled_digest` job sends each
person a rule warns one `stalled_digest` notification (counts in `payload`: `count`, `clients`, `sla_breached`,
`oldest_days`), linking to that list. Nothing stalled: no notification.

## Not done yet

- First response on screen (ticket detail, reports): needs an approved mockup.
- SLA compliance reports from `sla_events` (met vs. breached per period, agent, priority).
- Business hours and policies per source.
- Moving the resolution deadline when the priority changes.
