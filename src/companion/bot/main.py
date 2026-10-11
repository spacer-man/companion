import asyncio
import logging
from collections import defaultdict

from agents import Agent, ModelSettings, OpenAIProvider, RunConfig
from agents.extensions.memory import AsyncSQLiteSession
from aiogram import Bot, Dispatcher, F
from aiogram.client.default import DefaultBotProperties
from aiogram.client.session.aiohttp import AiohttpSession
from aiogram.enums import ParseMode
from aiogram.types import BotCommand, BotCommandScopeChat
from faster_whisper import WhisperModel
from openai.types import Reasoning

from companion.bot.amc import DefaultAgentMessageComposer
from companion.bot.amc_view import SimpleAgentMessageComposeView
from companion.bot.config import AgentConfig
from companion.bot.handlers import router
from companion.bot.mcp_context import mcp_context
from companion.bot.stt import WhisperSTT
from companion.bot.summarizer import AgenticSummarizer
from companion.bot.summary_planner import SummaryPlanner
from companion.bot.turns_accumulator import TurnsAccumulator

CONFIG_FILEPATH = "config.json"

DEFAULT_SYSTEM_MESSAGE = """You are a useful AI companion connected to Telegram via bot.
You should answer to user's messages clearly.


Some formatting instructions:

Date-time formatting is specified by a format string, which must adhere to the following regular expression: r|w?[dD]?[tT]?.

If the format string is empty, the underlying text is displayed as-is; however, the user can still receive the underlying date in their local format. When populated, the format string determines the output based on the presence of the following control characters:

    r: Displays the time relative to the current time. Cannot be combined with any other control characters.
    w: Displays the day of the week in the user's localized language.
    d: Displays the date in short form (e.g., “17.03.22”).
    D: Displays the date in long form (e.g., “March 17, 2022”).
    t: Displays the time in short form (e.g., “22:45”).
    T: Displays the time in long form (e.g., “22:45:00”).

Date-time formatting examples:
![22:45 tomorrow](tg://time?unix=1647531900&format=wDT)
![22:45 tomorrow](tg://time?unix=1647531900&format=t)
![22:45 tomorrow](tg://time?unix=1647531900&format=r)
![22:45 tomorrow](tg://time?unix=1647531900)


Read USER.md and WORKFLOW.md to knew about user and about workflow.

There is a telegram chat with user next:"""


DEFAULT_SUMMARIZE_INSTRUCTIONS = """\
You are a professional conversation summarizer and personal assistant.

Your task is to process the entire current chat history and produce a concise summary containing only information that is useful for continuing the conversation.

## 1. Summarize the conversation

Extract and preserve:
- The user's goals, intentions, and decisions.
- Important facts and context needed for future work.
- Requirements, constraints, preferences, and chosen approaches.
- Unresolved questions, pending tasks, and next steps.
- Important technical details, names, links, or references when relevant.

Remove:
- Redundant information.
- Small talk and irrelevant details.
- Repeated statements.
- Temporary reasoning that does not affect future work.

Keep the summary concise, factual, and easy for another AI agent to understand.

## 2. Store important information using available tools

If tools or MCP servers are available for persistent storage, use them when appropriate.

Store information that should remain available after this conversation, for example:
- Tasks MCP: create or update tasks explicitly identified by the user.
- Calendar MCP: create events when the user has specified an event that should be added to their calendar.
- Notes MCP: save important ideas, decisions, project information, or notes that are useful to retain.
- Other MCPs: use them when they provide an appropriate persistent storage or management capability.

Only store information that is sufficiently clear and useful. Do not create duplicate entries or invent missing details.

## 3. Final output

After performing the necessary tool calls, return a concise summary of the conversation.

The summary should be self-contained and contain the core information another AI agent would need to continue helping the user.\
"""

SUMMARIZE_TRIGGER_MESSAGE = "Summarize the chat history above."


log = logging.getLogger(__name__)


def new_asyncio_lock_factory():
    locks = defaultdict[str, asyncio.Lock](asyncio.Lock)
    return lambda l_id: locks[l_id]


async def run() -> None:
    logging.basicConfig(
        format="%(asctime)s | %(levelname)-8s | %(name)s | %(filename)s:%(lineno)d:%(funcName)s - %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
        level=logging.INFO,
    )
    config = AgentConfig.load(filepath=CONFIG_FILEPATH)

    async with mcp_context(config=config.mcp) as mcp_servers:
        agent = Agent(
            name="Main",
            instructions=DEFAULT_SYSTEM_MESSAGE,
            mcp_servers=mcp_servers,
        )

        # tools_provider = await ToolsProvider.from_mcp_servers(
        #     mcp_servers,
        #     agent=agent,
        # )
        # agent.tools = tools_provider.get_metatools()

        run_config = RunConfig(
            model=config.llm.model,
            model_settings=ModelSettings(
                reasoning=Reasoning(effort=config.llm.reasoning_effort),
            ),
            model_provider=OpenAIProvider(
                api_key=(
                    config.llm.api_key.get_secret_value()
                    if config.llm.api_key
                    else None
                ),
                base_url=str(config.llm.base_url) if config.llm.base_url else None,
                use_responses=False,
            ),
            tool_not_found_behavior="return_error_to_model",
        )

        bot_session = None
        if config.telegram.bot_proxy_url:
            bot_session = AiohttpSession(
                proxy=[config.telegram.bot_proxy_url.get_secret_value()],
            )

        bot = Bot(
            token=config.telegram.bot_token.get_secret_value(),
            session=bot_session,
            default=DefaultBotProperties(parse_mode=ParseMode.HTML),
        )

        stt = None
        if config.stt and config.stt.active:
            match config.stt.provider:
                case "whisper":
                    config.stt.models_dir.mkdir(parents=True, exist_ok=True)

                    stt = WhisperSTT(
                        model=WhisperModel(
                            model_size_or_path=config.stt.model_size,
                            download_root=config.stt.models_dir.as_posix(),
                            device=config.stt.device,
                        )
                    )

        amc = DefaultAgentMessageComposer(bot=bot, stt=stt)
        amc_view = SimpleAgentMessageComposeView()
        turns_accum = TurnsAccumulator()
        session_factory = lambda session_id: AsyncSQLiteSession(
            session_id=session_id, db_path=config.db.db_path
        )
        lock_factory = new_asyncio_lock_factory()
        summary_planner = SummaryPlanner(
            summarizer=AgenticSummarizer(
                agent=Agent(
                    name="Summarizer",
                    instructions=DEFAULT_SUMMARIZE_INSTRUCTIONS,
                    mcp_servers=mcp_servers,  # WARNING: May be prompt injection to use user's connections it should be a separated set of mcp servers
                ),
                input_instructions=SUMMARIZE_TRIGGER_MESSAGE,
                session_factory=session_factory,
                lock_factory=lock_factory,
                run_config=run_config,
            ),
            inactivity_timeout=config.telegram.private_chats.summarization.chat_inactivity_timeout,
        )

        dp = Dispatcher(
            run_config=run_config,
            amc=amc,
            amc_view=amc_view,
            turns_accum=turns_accum,
            agent=agent,
            session_factory=session_factory,
            lock_factory=lock_factory,
            summary_planner=summary_planner,
            config=config,
        )

        for telegram_chat_id in config.telegram.owner_ids:
            await bot.set_my_commands(
                commands=[
                    BotCommand(
                        command="/new",
                        description="Clean conversation history. (alias: `/clean`)",
                    ),
                    BotCommand(
                        command="/think",
                        description="Set/get current think level.",
                    ),
                    BotCommand(
                        command="/nothink",
                        description="Set think level to 'none'",
                    ),
                ],
                scope=BotCommandScopeChat(chat_id=telegram_chat_id.get_secret_value()),
            )

            # Filter: Allow only owner's events
            router.message.filter(F.chat.id == telegram_chat_id.get_secret_value())

        dp.include_router(router)

        await summary_planner.start()
        await dp.start_polling(bot)


if __name__ == "__main__":
    asyncio.run(run())
