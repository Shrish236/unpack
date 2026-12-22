"""Worker process: job slots, stuck-job recovery, and heartbeat."""

from __future__ import annotations

import asyncio
import logging
import os
import signal
import socket

from sqlalchemy import text

from ..config import require_valid_settings, settings
from ..db import session_scope
from . import queue
from .handlers import dispatch

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(name)s %(message)s")
log = logging.getLogger("unpack.worker")
WORKER_ID = f"{socket.gethostname()}-{os.getpid()}"


async def heartbeat(stop: asyncio.Event) -> None:
    while not stop.is_set():
        try:
            async with session_scope() as session:
                await session.execute(
                    text(
                        "INSERT INTO worker_heartbeat (worker_id, beat_at) VALUES (:w, now()) "
                        "ON CONFLICT (worker_id) DO UPDATE SET beat_at = now()"
                    ),
                    {"w": WORKER_ID},
                )
        except Exception as exc:
            log.warning("heartbeat failed: %s", type(exc).__name__)
        await _sleep(stop, 10)


async def job_slot(stop: asyncio.Event) -> None:
    while not stop.is_set():
        try:
            job = await queue.claim()
        except Exception as exc:
            log.warning("claim failed: %s", type(exc).__name__)
            await _sleep(stop, 2)
            continue
        if job is None:
            await _sleep(stop, 1)
            continue
        try:
            await asyncio.wait_for(dispatch(job["type"], job["payload"]), timeout=settings.JOB_STUCK_SECONDS * 0.8)
            await queue.finish(job["id"])
        except Exception as exc:
            message = type(exc).__name__  # the text of an error could hold private data
            retry_after = getattr(exc, "retry_after", None)
            log.warning("job %s (%s) failed: %s", job["id"], job["type"], message[:300])
            if job["attempts"] >= job["max_attempts"]:
                await queue.fail(job["id"], message)
            else:
                await queue.retry_later(job["id"], job["attempts"], message, delay_seconds=retry_after)


async def recovery_loop(stop: asyncio.Event) -> None:
    while not stop.is_set():
        try:
            reset = await queue.reset_stuck(settings.JOB_STUCK_SECONDS)
            if reset:
                log.info("reset %s stuck jobs", reset)
        except Exception as exc:
            log.warning("stuck-job recovery tick failed: %s", type(exc).__name__)
        await _sleep(stop, max(10, int(settings.RECONCILE_INTERVAL_SECONDS or 10)))


async def daily_loop(stop: asyncio.Event) -> None:
    """Retention and tidying, once an hour. Safe to run on several workers."""
    while not stop.is_set():
        try:
            await queue.enqueue_standalone("retention", {}, dedupe_key="retention")
            await queue.drop_old()
        except Exception as exc:
            log.warning("could not queue the daily work: %s", type(exc).__name__)
        await _sleep(stop, 3600)


async def pulls_loop(stop: asyncio.Event) -> None:
    """Follow open pull requests: often on localhost, where GitHub can't tell us, and elsewhere now and then as a safety net."""
    every = 45 if settings.is_local else 1800
    while not stop.is_set():
        try:
            await queue.enqueue_standalone("follow_pulls", {}, dedupe_key="follow_pulls", max_attempts=1)
        except Exception as exc:
            log.warning("could not queue the look at pull requests: %s", type(exc).__name__)
        await _sleep(stop, every)


async def _sleep(stop: asyncio.Event, seconds: float) -> None:
    try:
        await asyncio.wait_for(stop.wait(), timeout=seconds)
    except TimeoutError:
        pass


async def run_worker() -> None:
    require_valid_settings()
    log.info("Unpack worker %s starting (%s job slots)", WORKER_ID, settings.WORKER_CONCURRENCY)
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            loop.add_signal_handler(sig, stop.set)
        except NotImplementedError:
            pass
    tasks = [asyncio.create_task(heartbeat(stop)), asyncio.create_task(recovery_loop(stop)), asyncio.create_task(daily_loop(stop)),
             asyncio.create_task(pulls_loop(stop))]
    tasks += [asyncio.create_task(job_slot(stop)) for _ in range(settings.WORKER_CONCURRENCY)]
    await stop.wait()
    log.info("worker shutting down")
    for task in tasks:
        task.cancel()
    await asyncio.gather(*tasks, return_exceptions=True)


def main() -> None:
    asyncio.run(run_worker())


if __name__ == "__main__":
    main()
