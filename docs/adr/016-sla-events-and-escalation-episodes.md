# ADR-016: SLA events, first response clock and escalation episodes

**Status:** Accepted
**Date:** 2026-12-04

## Context

Until 1.10.0 the SLA kept only the current state on the ticket row (`sla_started_at`, `sla_due_at`,
`sla_paused_since`, `resolved_at`). Three problems followed:

- **No history.** Nothing said when a ticket was paused, resumed or breached, so compliance could not be
  measured per period. `sla_status` is `met` for every terminal ticket, and the reports counted as overdue only
  tickets still open: a ticket resolved late passed for on time.
- **No first response.** How long a client waited for the team's first reply was not measured at all.
- **Escalation noise.** A rule acted again every time its cooldown ran out while the ticket stayed put. The
  2026-09 fix reused one note per ticket and rule instead of adding a new one, but it rewrote that note and moved
  its timestamp to the end of the conversation on every run ("no news, run #14"). Two internal backlog tickets
  carried 14 such runs in three months. The rule also counted its own note and event as activity.

## Decision

1. **`sla_events`**, append-only, one row per transition of either clock (`started`, `paused`, `resumed`,
   `stopped`, `due_overridden`, `breached`, `first_response`, `first_response_breached`), with the deadline in
   force and a small payload. Written by `SlaService` in the same transaction as the change, so every path that
   changes status (API, ingest, auto-close, bulk, merge) records it. The ticket row stays the source of the
   current state; the events are for metrics. Not `ticket_events`: that table holds what sources send and what
   the team does, as opaque payloads, and metrics want typed rows and their own indexes.
2. **One breach per ticket, kind and deadline**, by a partial unique index and `INSERT … ON CONFLICT DO
   NOTHING`. The `sla_breach` worker job (every 5 minutes) finds passed deadlines; a late finish or a late first
   reply records its breach at once. `occurred_at` is the deadline itself, so the history is right even when the
   worker notices late. A deadline moved by a resume or an override can breach again.
3. **First response clock**: `sla_policies.first_response_hours` (null by default: no clock until someone sets a
   target), `tickets.first_response_due_at` set at creation for client tickets of system sources, and
   `tickets.first_response_at` at the first public message with an author user. Alerts and internal tickets have
   no deadline. Canned replies now record their author, so they count.
4. **Escalation acts once per state.** Each trigger defines the state it matched and since when: the last real
   activity (`no_update`), the last assignment (`unassigned_time`), the deadline (`sla_breach`,
   `sla_at_risk`). `ticket_escalations.state_key` records it. Same state as the last time: the ticket is
   *stalled* and the rule does nothing. A different state: the rule acts, no sooner than its cooldown. Each
   notice is a new note (the old one is never edited or moved), with a mention notification for its audience.
   Escalation's own notes and events are not activity.
5. **Stalled tickets are a list, not repeated notes**: `GET /v1/escalation/stalled`, the `stalled` filter of the
   ticket list (and of the MCP), and a weekly `stalled_digest` notification per person a rule warns (Monday
   08:00), linking to the inbox scoped to that list (mockup approved).
6. **Internal tickets per rule**: `escalation_rules.include_internal`, off by default for `no_update` rules (an
   internal ticket is the team's own backlog), on for the others.

## Consequences

- Upgrading creates no burst: a `ticket_escalations` row from before 1.11.0 has no key, and counts as the notice
  of the current state when it fired after that state began. Old notes stay as they are.
- On its first run the breach job records a `breached` event for every ticket already overdue, dated at its
  deadline. It sends nothing.
- Tickets created before 1.11.0 have `first_response_at` from a backfill and no first response deadline, and no
  event history before the upgrade.
- Finding stalled tickets evaluates every active rule against the active tickets (a few batched queries per
  rule). Fine at a few hundred active tickets; a cached list would be the next step.
- Reports on compliance, first response on screen, and per-source policies are left for later.
