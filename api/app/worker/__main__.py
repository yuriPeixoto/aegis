"""Entry point of the aegis-worker (ADR-014).

python -m app.worker                              deliver webhooks and run jobs
python -m app.worker run-once <job> [--dry-run]   run one job now and print its result
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import json
import logging
import signal
import sys

import httpx

import app.models  # noqa: F401 — registers every model, as the API does
from app.core.config import settings
from app.core.database import AsyncSessionLocal, engine
from app.services.job_runner import JOBS, RunOutcome, Trigger, run_job
from app.worker.delivery import OutboxDeliverer
from app.worker.scheduler import JobScheduler

logger = logging.getLogger("app.worker")


def _install_stop_handlers(stop: asyncio.Event) -> None:
    loop = asyncio.get_running_loop()
    for signal_number in (signal.SIGTERM, signal.SIGINT):
        # Windows (development) has no signal handlers: Ctrl+C still ends the process.
        with contextlib.suppress(NotImplementedError):
            loop.add_signal_handler(signal_number, stop.set)


async def serve() -> None:
    stop = asyncio.Event()
    _install_stop_handlers(stop)
    logger.info("worker: starting (version %s, jobs: %s)", settings.app_version, ", ".join(JOBS))
    try:
        async with httpx.AsyncClient() as http_client:
            deliverer = OutboxDeliverer(AsyncSessionLocal, http_client)
            scheduler = JobScheduler(AsyncSessionLocal)
            async with asyncio.TaskGroup() as tasks:
                tasks.create_task(deliverer.run_forever(stop))
                tasks.create_task(scheduler.run_forever(stop))
    finally:
        await engine.dispose()
    logger.info("worker: stopped")


async def run_once(job_name: str, dry_run: bool) -> int:
    try:
        async with AsyncSessionLocal() as session:
            result = await run_job(session, JOBS[job_name], trigger=Trigger.CLI, dry_run=dry_run)
    finally:
        await engine.dispose()
    report = {
        "job": job_name,
        "dry_run": dry_run,
        "outcome": result.outcome,
        "result": result.result,
        "error": result.error,
    }
    print(json.dumps(report, indent=2, ensure_ascii=False, default=str))
    return 0 if result.outcome == RunOutcome.SUCCESS else 1


def _parse_args(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(prog="python -m app.worker", description=__doc__)
    commands = parser.add_subparsers(dest="command")
    once = commands.add_parser("run-once", help="run one job now and print its result")
    once.add_argument("job", choices=sorted(JOBS))
    once.add_argument(
        "--dry-run", action="store_true", help="roll everything back and record nothing"
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = _parse_args(sys.argv[1:] if argv is None else argv)
    logging.basicConfig(
        level=logging.DEBUG if settings.debug else logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    if args.command == "run-once":
        return asyncio.run(run_once(args.job, args.dry_run))
    asyncio.run(serve())
    return 0


if __name__ == "__main__":
    sys.exit(main())
