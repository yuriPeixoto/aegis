"""Entry point of the aegis-worker: ``python -m app.worker`` (ADR-014)."""

from __future__ import annotations

import asyncio
import contextlib
import logging
import signal

import httpx

import app.models  # noqa: F401 — registers every model, as the API does
from app.core.config import settings
from app.core.database import AsyncSessionLocal, engine
from app.worker.delivery import OutboxDeliverer

logger = logging.getLogger("app.worker")


def _install_stop_handlers(stop: asyncio.Event) -> None:
    loop = asyncio.get_running_loop()
    for signal_number in (signal.SIGTERM, signal.SIGINT):
        # Windows (development) has no signal handlers: Ctrl+C still ends the process.
        with contextlib.suppress(NotImplementedError):
            loop.add_signal_handler(signal_number, stop.set)


async def run() -> None:
    stop = asyncio.Event()
    _install_stop_handlers(stop)
    logger.info("worker: starting (version %s)", settings.app_version)
    async with httpx.AsyncClient() as http_client:
        deliverer = OutboxDeliverer(AsyncSessionLocal, http_client)
        try:
            await deliverer.run_forever(stop)
        finally:
            await engine.dispose()
    logger.info("worker: stopped")


def main() -> None:
    logging.basicConfig(
        level=logging.DEBUG if settings.debug else logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    asyncio.run(run())


if __name__ == "__main__":
    main()
