from .app_state import app_state


def get_chat_db():
    return app_state.chat_db


def get_chat_history_cache():
    return app_state.chat_history_cache


def get_message_handler():
    return app_state.message_handler


def get_agent():
    return app_state.agent


def get_agent_semaphore():
    return app_state.agent_semaphore
