"""`python -m runner` (or `agentharness-runner`): start a runner process."""

from __future__ import annotations

import asyncio
import contextlib
import logging
import signal
import sys

from telemetry import setup_telemetry

from runner.config import get_runner_settings
from runner.worker import Runner


async def _main() -> None:
    runner = Runner(get_runner_settings())
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        with contextlib.suppress(NotImplementedError):  # Windows: Ctrl+C raises instead
            loop.add_signal_handler(sig, runner.stop)
    await runner.serve()


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    setup_telemetry("agentharness-runner")
    if sys.platform == "win32":
        # asyncpg needs a selector event loop on Windows.
        asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())
    with contextlib.suppress(KeyboardInterrupt):
        asyncio.run(_main())


if __name__ == "__main__":
    main()
