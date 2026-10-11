import asyncio
import logging
from collections.abc import Callable

from agents import Agent, RunConfig, Runner, SessionABC
from aiogram import Router
from aiogram.types import Message as AiogramMessage

from companion.bot.aa_view import TelegramifyAgentAnswerView
from companion.bot.amc import AgentMessageComposerABC
from companion.bot.config import AgentConfig
from companion.bot.summary_planner import SummaryPlanner
from companion.bot.turns_accumulator import TurnsAccumulator
from companion.bot.utils import core_to_openai_message_convert

log = logging.getLogger(__name__)

router = Router(name="user_account")


@router.business_message()
async def process_user_account_message(
    message: AiogramMessage,
    session_factory: Callable[[str], SessionABC],
    lock_factory: Callable[[str], asyncio.Lock],
    amc: AgentMessageComposerABC,
    agent: Agent,
    turns_accum: TurnsAccumulator,
    run_config: RunConfig,
    config: AgentConfig,
    summary_planner: SummaryPlanner,
    max_agent_turns: int = 30,
) -> None:
    session_id = f"ua:{message.chat.id}"  # 'ua:' - user account's session prefix
    session = session_factory(session_id)
    await summary_planner.update_last_conversation_time(session_id)

    input_message = await amc.compose(role="user", message=message)

    if not (
        (msg_text := message.text or message.caption)
        and msg_text.startswith(config.telegram.call_agent_prefix)
        and message.from_user
        and message.from_user.id in config.telegram.get_open_owner_ids()
    ):
        async with lock_factory(session_id):
            await session.add_items([core_to_openai_message_convert(input_message)])
        return

    turn = await turns_accum.feed_message(message=input_message, session_id=session_id)
    if not turn:  # If turn was edited then return
        return

    stream = Runner.run_streamed(
        max_turns=max_agent_turns,
        starting_agent=agent,
        input=[core_to_openai_message_convert(turn)],
        run_config=run_config,
        session=session,
    )
    answer_view = TelegramifyAgentAnswerView.from_message(message)

    async with lock_factory(session_id):
        await answer_view.stream_answer(stream)

    await summary_planner.update_last_conversation_time(session_id)
