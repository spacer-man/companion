import asyncio
from collections.abc import Callable

from agents import Agent, RunConfig, Runner, SessionABC

DEFAULT_COPY_SESSION_ID_PREFIX = "copy:"


class AgenticSummarizer:
    def __init__(
        self,
        agent: Agent,
        input_instructions: str,
        session_factory: Callable[[str], SessionABC],
        lock_factory: Callable[[str], asyncio.Lock],
        max_agent_turns: int | None = None,
        run_config: RunConfig | None = None,
        copy_session_id_prefix: str | None = None,
    ) -> None:
        self._agent = agent
        self._input_instructions = input_instructions
        self._session_factory = session_factory
        self._max_agent_turns = max_agent_turns
        self._run_config = run_config
        self._copy_session_id_prefix = (
            copy_session_id_prefix or DEFAULT_COPY_SESSION_ID_PREFIX
        )
        self._lock_factory = lock_factory

    async def make_summary(self, session_id: str) -> None:
        copy_session_id = self._copy_session_id_prefix + session_id
        session, copy_session = (
            self._session_factory(session_id),
            self._session_factory(copy_session_id),
        )
        async with self._lock_factory(session_id):
            session_items = await session.get_items()
            await session.clear_session()  # Raice condition still may be

        async with self._lock_factory(copy_session_id):
            await copy_session.add_items(session_items)
            await Runner.run(
                max_turns=self._max_agent_turns,
                starting_agent=self._agent,
                input=self._input_instructions,
                run_config=self._run_config,
                session=copy_session,
            )
            await copy_session.clear_session()
