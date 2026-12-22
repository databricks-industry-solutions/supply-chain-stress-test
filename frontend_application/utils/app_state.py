import asyncio
import logging
from typing import Optional

from .chat_database import ChatDatabase
from .chat_history_cache import ChatHistoryCache
from .config import LLM_ENDPOINT, MAX_CONCURRENT_AGENT_RUNS
from .message_handler import MessageHandler

logger = logging.getLogger(__name__)


class AppState:
    def __init__(self):
        self.chat_db: Optional[ChatDatabase] = None
        self.chat_history_cache: Optional[ChatHistoryCache] = None
        self.message_handler: Optional[MessageHandler] = None
        self.agent = None
        self.agent_semaphore: Optional[asyncio.Semaphore] = None

    async def startup(self):
        # Imported here so that importing the web app does not require agent credentials.
        from agent.supply_chain_agent import SupplyChainAgent

        self.chat_db = ChatDatabase()
        self.chat_history_cache = ChatHistoryCache(self.chat_db)
        self.message_handler = MessageHandler(self.chat_db, self.chat_history_cache)
        self.agent = SupplyChainAgent(llm_endpoint=LLM_ENDPOINT)
        self.agent_semaphore = asyncio.Semaphore(MAX_CONCURRENT_AGENT_RUNS)
        logger.info("Agent ready (LLM endpoint %s, dataset %s)", LLM_ENDPOINT, self.agent.dataset.path)

    async def shutdown(self):
        if self.chat_db is not None:
            self.chat_db.engine.dispose()


app_state = AppState()
