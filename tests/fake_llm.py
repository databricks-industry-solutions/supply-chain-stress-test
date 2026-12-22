"""A scripted chat model: first asks for the optimization tool, then answers."""
from typing import Any

from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import AIMessage, ToolMessage
from langchain_core.outputs import ChatGeneration, ChatResult


class ScriptedChatModel(BaseChatModel):
    node: str = "T2_1"
    ttr: float = 4

    @property
    def _llm_type(self) -> str:
        return "scripted"

    def bind_tools(self, tools: Any, **kwargs: Any):
        return self

    def _generate(self, messages, stop=None, run_manager=None, **kwargs) -> ChatResult:
        tool_results = [m for m in messages if isinstance(m, ToolMessage)]
        if not tool_results:
            message = AIMessage(content="", tool_calls=[{
                "id": "call_1", "name": "optimization_tool",
                "args": {"disrupted": [self.node], "ttr": self.ttr}}])
        else:
            message = AIMessage(content=f"Analysis complete for {self.node}.")
        return ChatResult(generations=[ChatGeneration(message=message)])
