# ADR-014: Transactional outbox and the aegis-worker

**Status:** Accepted
**Date:** 2026-12-04

## Context

Aegis reports changes back to each source system (status, replies, assignment, checklist, deadline, CSAT
request) by webhook. Until 1.10.0 every webhook was a FastAPI `BackgroundTask`, or a task created after
commit for status changes: one POST with a 10-second timeout, no retry, a log line on failure. A webhook
was lost whenever the receiver was down, slow or answered 5xx, when gunicorn restarted with the task
pending, and when the change came from a script without a running event loop. The drift between Aegis and
the source systems that this produced (Aegis #1436, #1437, #1447) was patched by a reconciliation sweep on
the source side, not prevented.

Periodic work ran from the server's crontab through a shell script that logged in as an admin service user
(password in the script) and called HTTP routes. Nothing logged a failed call, and the auto-close route the
cron called never existed, so auto-close never ran. Job services committed by themselves, so a script's
`--dry-run` committed anyway.

A typical installation runs on one server with one PostgreSQL database and a few thousand tickets. The rule
for storage is PostgreSQL before any other store, until a pain has a name.

## Decision

1. **Outbox in PostgreSQL.** A webhook is a row in `outbox_events` (source, ticket, event type, payload),
   written in the transaction of the change it reports:
   - status changes by the `after_flush` hook in `ticket_sync_hooks` (an `INSERT … SELECT` that only queues
     when the source has a webhook URL), so a rollback drops the webhook with the change and every code path
     is covered, scripts and jobs included;
   - everything else through `enqueue_webhook(db, ticket, event_type, payload)`, before the route's commit.
     Where a service commits internally (assignment, bulk update, replies, checklist), the event is written
     right after, in a second commit before the response. A crash between the two commits would lose it; that
     window is milliseconds, against every failed delivery before. Moving those commits up into the routes is
     left for when those services are touched.
2. **One process, `python -m app.worker`**, next to the API (systemd unit `aegis-worker`), with two loops:
   - **delivery**: claims due events with `FOR UPDATE SKIP LOCKED` and a 60-second lease, sends them outside
     any transaction, records every attempt in `outbox_deliveries` (status code, error, duration).
     Retries after 30 s, 2 min, 10 min, 30 min, then hourly; gives up (`dead`, with the reason) 24 h after
     the event was written, at once on a 4xx other than 408/425/429, or when the source has no webhook URL.
     The destination and secret are read from the source at delivery time.
   - **jobs**: escalation every 30 minutes; auto-close (02:00), cleanup (03:00) and calendar reminders
     (08:00) daily in `AEGIS_SCHEDULER_TIMEZONE`.
3. **Per-ticket order.** An event is claimed only when no earlier event of the same ticket is pending. A
   ticket whose head event is being retried holds back its own later events, not other tickets'.
4. **At least once.** A worker that dies mid-request leaves its lease to expire and the event is sent again.
   Every request carries `X-Aegis-Delivery` (the event id) so a receiver can drop a repeat, plus
   `X-Aegis-Event` and the existing `X-Aegis-Signature`.
5. **Jobs under advisory locks.** A run is one transaction holding `pg_try_advisory_xact_lock` for the job;
   a second worker, or an admin's "run now", skips (409 for the route) instead of running it twice. Every run
   is recorded in `job_runs`; the scheduler decides from that history, so a restart neither skips nor repeats
   a run, and waits at least 5 minutes after any attempt. Job services never commit; the runner commits, or
   rolls back for `run-once <job> --dry-run`.
6. **Polling, not notifications.** The delivery loop polls every 2 seconds when idle. `LISTEN/NOTIFY` can
   cut the latency later (it is planned for real-time notifications anyway); at this volume polling costs
   nothing measurable.
7. **Retention.** The cleanup job deletes delivered events after 30 days and given-up events and job runs
   after 90. It also forgets alert `event_id`s (`alert_events`, the idempotency record of
   `/v1/ingest/alerts`) after 90 days.

## Consequences

- A webhook to a receiver that is down is delivered when it comes back, in order, without anyone acting.
  Failures are visible in `outbox_events` (`last_error`) and `outbox_deliveries`; no screen yet.
- Deploys have one more unit to restart, and it must run with the API's working directory (agent-reply
  attachments are read from `uploads/` at delivery time, which keeps large files out of the outbox rows).
- No crontab entries, no service-user password on disk. The scheduler's timezone is a setting.
- Receivers may see a webhook twice and should use `X-Aegis-Delivery` to ignore a repeat.
- The outbox is also where publishing domain events to a message broker would start (a consumer of
  "ticket created" or "status changed"), without touching the code that changes tickets.

## Alternatives considered

- **Retrying inside the request or the BackgroundTask**: still lost on restart, and slows the response.
- **Redis-based queue (RQ, arq, Celery)**: a second store to run, secure and back up, and the enqueue would no
  longer share the transaction of the change; PostgreSQL with `SKIP LOCKED` covers this volume.
- **Keeping cron, fixing the route**: keeps the admin password on disk and silent failures, and cannot share
  a lock with the manual "run now".
