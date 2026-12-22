"""Runs the supply chain agent in-process and streams its progress as server-sent events.

The agent (LangGraph + Pyomo) is synchronous and CPU bound, so each turn runs in a
worker thread and pushes messages back to the event loop through an asyncio queue.
Every turn is recorded as one MLflow trace; its ID is returned to the UI so user
feedback can be attached to the trace.
"""
import asyncio
import contextvars
import json
import logging
import threading
import time
import uuid
from typing import AsyncGenerator, Optional

import mlflow

from .data_utils import create_response_data
from .message_handler import MessageHandler

logger = logging.getLogger(__name__)


def format_tool_call(tool_call: dict) -> str:
    """Render a tool call as the marked-up block the UI's ToolExecutionSection parses."""
    name = tool_call.get("function", {}).get("name", "unknown_tool")
    raw_args = tool_call.get("function", {}).get("arguments") or "{}"
    try:
        args = json.loads(raw_args)
        formatted = json.dumps(args, indent=2, ensure_ascii=False) if args else "(none)"
    except (json.JSONDecodeError, TypeError):
        formatted = raw_args
    separator = "\n" if formatted != "(none)" else " "
    return (f"\n\n<!-- TOOL_START -->\n🔧 Using tool: {name}\n\nTool: {name}\n"
            f"Arguments:{separator}{formatted}\n<!-- TOOL_END -->\n")


def format_tool_response(content: str) -> str:
    """Render a tool result (JSON when possible) as a marked-up block for the UI."""
    try:
        content = json.dumps(json.loads(content), indent=2, ensure_ascii=False)
    except (json.JSONDecodeError, TypeError):
        pass
    return f"\n\n<!-- TOOL_RESPONSE_START -->\n🔧 Tool response:\n\n{content}\n<!-- TOOL_RESPONSE_END -->\n"


def _run_agent_in_thread(agent, messages: list[dict], loop: asyncio.AbstractEventLoop,
                         queue: asyncio.Queue) -> None:
    def emit(kind: str, payload=None):
        loop.call_soon_threadsafe(queue.put_nowait, (kind, payload))

    trace_id: Optional[str] = None
    try:
        with mlflow.start_span(name="SupplyChainAgent", span_type="AGENT") as span:
            trace_id = span.trace_id
            span.set_inputs({"messages": messages})
            final = ""
            for message in agent.stream(messages):
                if message["role"] == "assistant" and not message.get("tool_calls"):
                    final = message.get("content") or final
                emit("message", message)
            span.set_outputs({"content": final})
        emit("done", trace_id)
    except Exception as exc:  # surfaced to the user as an error message
        logger.exception("Agent run failed")
        emit("error", exc)


async def stream_agent_response(
    agent,
    messages: list[dict],
    session_id: str,
    user_id: str,
    user_info: dict,
    message_handler: MessageHandler,
    semaphore: asyncio.Semaphore,
) -> AsyncGenerator[str, None]:
    """Yield SSE `data:` events with the accumulated assistant message, then `event: done`."""
    message_id = str(uuid.uuid4())
    start = time.time()
    ttft = None
    content = ""
    tool_calls: list = []
    tool_responses: list = []
    trace_id = None

    async with semaphore:
        loop = asyncio.get_running_loop()
        queue: asyncio.Queue = asyncio.Queue()
        ctx = contextvars.copy_context()
        threading.Thread(
            target=ctx.run, args=(_run_agent_in_thread, agent, messages, loop, queue), daemon=True
        ).start()

        while True:
            kind, payload = await queue.get()
            if kind == "message":
                if ttft is None:
                    ttft = time.time() - start
                if payload.get("tool_calls"):
                    tool_calls.extend(payload["tool_calls"])
                    if payload.get("content"):
                        content += payload["content"]
                    content += "".join(format_tool_call(c) for c in payload["tool_calls"])
                elif payload["role"] == "tool":
                    tool_responses.append(payload.get("content", ""))
                    content += format_tool_response(payload.get("content", ""))
                else:
                    content += payload.get("content", "")
                data = create_response_data(message_id, content, None, ttft, time.time() - start,
                                            None, None, tool_calls or None, tool_responses or None)
                yield f"data: {json.dumps(data)}\n\n"
            elif kind == "done":
                trace_id = payload
                break
            else:  # error
                error = message_handler.create_error_message(
                    session_id=session_id, user_id=user_id,
                    error_content=f"Sorry, something went wrong while running the analysis: {payload}",
                )
                yield f"data: {error.model_dump_json()}\n\n"
                yield "event: done\ndata: {}\n\n"
                return

    metrics = {"timeToFirstToken": ttft, "totalTime": time.time() - start}
    message_handler.create_message(
        message_id=message_id, content=content, role="assistant", session_id=session_id,
        user_id=user_id, user_info=user_info, metrics=metrics, trace_id=trace_id,
        tool_calls=tool_calls or None,
    )
    # Final event carries the trace ID so the feedback buttons can reference it.
    data = create_response_data(message_id, content, None, ttft, metrics["totalTime"],
                                None, trace_id, tool_calls or None, tool_responses or None)
    yield f"data: {json.dumps(data)}\n\n"
    yield "event: done\ndata: {}\n\n"
