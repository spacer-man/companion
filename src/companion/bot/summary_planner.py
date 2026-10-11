import asyncio
import logging
import time
from typing import Protocol

DEFAULT_INACTIVITY_TIMEOUT = 60.0 * 60.0
DEFAULT_CHECK_TIMEOUT = 1.0

log = logging.getLogger(__name__)


class Summarizer(Protocol):
    async def make_summary(self, session_id: str) -> None:
        pass


class SummaryPlanner:
    def __init__(
        self,
        summarizer: Summarizer,
        inactivity_timeout: float | None = None,
        check_timeout: float | None = None,
    ) -> None:
        self._summarizer = summarizer
        self._inactivity_timeout = inactivity_timeout or DEFAULT_INACTIVITY_TIMEOUT
        self._check_timeout = check_timeout or DEFAULT_CHECK_TIMEOUT
        self._data = dict[str, float]()

    async def start(self) -> None:
        asyncio.create_task(self._run())

    async def _run(self) -> None:
        while True:
            now = time.monotonic()
            for session_id, checkpoint in list(self._data.items()):
                if checkpoint + self._inactivity_timeout < now:
                    log.info("Create task to make summary for session `%s`", session_id)
                    asyncio.create_task(self._summarizer.make_summary(session_id))
                    self._data.pop(session_id)
            await asyncio.sleep(self._check_timeout)

    async def update_last_conversation_time(self, session_id: str) -> None:
        self._data[session_id] = time.monotonic()
