"""Supply chain stress-testing agent.

A LangGraph tool-calling agent that answers supply chain questions by reading the
operational dataset from a Unity Catalog Volume and running the TTR/TTS
optimization models from ``scripts/utils.py``.

The same module is used in three places:

* the agent notebooks (``agent/01_build_agent``, ``agent/02_evaluate_agent``),
* the Databricks App (``frontend_application``), which runs the agent in-process,
* the offline tests (``tests/``).

The LLM is a Databricks Foundation Model endpoint called through its
OpenAI-compatible API. Authentication always comes from the Databricks SDK's
default credential chain: the notebook user on a cluster, the app's service
principal on Databricks Apps, or a CLI profile locally. No tokens are configured
by hand.

Configuration (constructor arguments, falling back to environment variables):

* ``LLM_ENDPOINT``       – serving endpoint name (default ``databricks-claude-sonnet-5-5``)
* ``OPERATIONAL_VOLUME`` – ``catalog.schema.volume`` that holds ``dataset_small.json``
"""
from __future__ import annotations

import json
import os
import sys
import threading
import time
from pathlib import Path
from typing import Any, Iterator, Optional

import httpx
import mlflow
from databricks.sdk import WorkspaceClient
from langchain_core.messages import AIMessage, BaseMessage, SystemMessage, ToolMessage
from langchain_core.tools import tool
from langchain_openai import ChatOpenAI
from langgraph.graph import END, START, MessagesState, StateGraph
from langgraph.prebuilt import ToolNode, tools_condition

# The optimization models live in scripts/utils.py at the repository root.
_REPO_ROOT = Path(__file__).resolve().parents[1]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))
from scripts import utils  # noqa: E402

DEFAULT_LLM_ENDPOINT = "databricks-claude-sonnet-5-5"
DEFAULT_VOLUME = "supply_chain_stress_test.data.operational"
DATASET_FILE = "dataset_small.json"
DATASET_CACHE_SECONDS = 600

SYSTEM_PROMPT = """You are a helpful assistant that answers questions about supply chain. Questions outside this topic are considered irrelevant. You use a set of tools to provide answers. You may need to execute multiple tools in sequence to build up the final answer. When you receive a request, first plan the steps carefully and then execute.

When interpreting the output of the optimization tool, make use of the following descriptions of the parameters, decision variables and metric.

- Below are the definitions of the metrics:
Metrics               | What it represents
TTR                   | Stands for time to recover. Recovery time for a node or group after a disruption.               |
TTS                   | Stands for time to survive. TTS indicates how long the network can meet demand with no loss.    |

- Below are the definitions of the model parameters:
Parameters            | What it represents                                                                                      |
tier1 / tier2 / tier3 | Lists of node IDs in each tier.                                                                         |
edges                 | Directed links `(source, target)` showing which node supplies which.                                    |
material_type         | List of all material types.                                                                             |
supplier_material_type| Material type each supplier produces and supplies.                                                      |
f                     | Profit margin for each Tier 1 node's finished product.                                                  |
s                     | On-hand inventory units at every node.                                                                  |
d                     | Demand per time unit for Tier 1 products.                                                               |
c                     | Production capacity per time unit at each node.                                                         |
r                     | Number of material types (k) required to make one unit of node j.                                       |
N_minus               | For each node j (Tier 1 or 2), the set of material types it requires.                                   |
N_plus                | For each supplier i (Tier 2 or 3), the set of downstream nodes j it feeds.                              |
P                     | For each (j, material_part) pair, a list of upstream suppliers i that provides it (multi-sourcing view).|

- Below are the definitions of decision variables (the optimization tool reports only non-zero values):
Decision Variables    | What it represents                                                                                 |
l                     | Production volume lost of the product of the node.                                                 |
u                     | Total production volume of the node during the ttr.                                                |
y                     | Allocation of upstream node to downsteam node during the ttr.                                      |

Report the profit loss during the recovery period. When giving recommendations, compare the optimized network with and without the disruption, and base the analysis on the differences in the decision variables. Include detailed action plans, a clear summary of the best actions for this scenario, and precise numbers wherever possible. The users of this tool are business analysts, so keep the language simple and avoid technical terms. Finally, ensure that the final report is fewer than 500 words.
"""


class _DatabricksAuth(httpx.Auth):
    """Adds fresh Databricks credentials to every request (OAuth tokens rotate hourly)."""

    def __init__(self, client: WorkspaceClient):
        self._client = client

    def auth_flow(self, request):
        request.headers.update(self._client.config.authenticate())
        yield request


def volume_path(volume: str) -> str:
    """Accept a Volume as ``catalog.schema.volume`` or as ``/Volumes/catalog/schema/volume``."""
    volume = volume.strip().rstrip("/")
    if volume.startswith("/Volumes/"):
        return volume
    parts = volume.split(".")
    if len(parts) != 3 or not all(parts):
        raise ValueError(f"Expected a Volume as catalog.schema.volume or /Volumes/..., got {volume!r}")
    return "/Volumes/" + "/".join(parts)


class _DatasetCache:
    """Loads the operational dataset from a UC Volume and caches it briefly."""

    def __init__(self, client: WorkspaceClient, volume: str):
        self.path = f"{volume_path(volume)}/{DATASET_FILE}"
        self._client = client
        self._data: Optional[dict] = None
        self._loaded_at = 0.0
        self._lock = threading.Lock()

    def get(self) -> dict:
        with self._lock:
            if self._data is None or time.time() - self._loaded_at > DATASET_CACHE_SECONDS:
                with self._client.files.download(self.path).contents as fh:
                    self._data = json.load(fh)
                self._loaded_at = time.time()
            return self._data


def _nonzero_variables(model) -> dict[str, dict[str, float]]:
    """Collect non-zero decision variables of a solved Pyomo model, keyed by name."""
    import pyomo.environ as pyo

    out: dict[str, dict[str, float]] = {}
    for var in model.component_data_objects(ctype=pyo.Var, active=True):
        value = pyo.value(var, exception=False)
        if value is None or abs(value) < 1e-9:
            continue
        index = var.index()
        key = "->".join(index) if isinstance(index, tuple) else str(index)
        out.setdefault(var.parent_component().name, {})[key] = round(value, 4)
    return out


def run_stress_test(dataset: dict, disrupted: list[str], ttr: float) -> dict[str, Any]:
    """Solve the TTR model with and without the disruption plus the TTS model.

    Returns a compact, JSON-serializable summary suitable for an LLM.
    """
    nodes = set(dataset["tier2"]) | set(dataset["tier3"])
    unknown = sorted(set(disrupted) - nodes)
    if unknown:
        return {"error": f"Unknown or non-disruptable nodes: {unknown}. "
                         f"Disruptable nodes are tier 2 and tier 3 suppliers, e.g. {sorted(nodes)[:5]}."}

    baseline = utils.build_and_solve_ttr(dataset, [], ttr, True)
    disrupted_df = utils.build_and_solve_ttr(dataset, disrupted, ttr, True)
    tts_df = utils.build_and_solve_tts(dataset, disrupted, False)

    return {
        "disrupted": disrupted,
        "ttr": ttr,
        "termination_condition": str(disrupted_df["termination_condition"].iloc[0]),
        "lost_profit_without_disruption": float(baseline["lost_profit"].iloc[0]),
        "lost_profit_with_disruption": float(disrupted_df["lost_profit"].iloc[0]),
        "tts": float(tts_df["tts"].iloc[0]),
        "optimized_network_without_disruption": _nonzero_variables(baseline["model"].iloc[0]),
        "optimized_network_with_disruption": _nonzero_variables(disrupted_df["model"].iloc[0]),
    }


def _build_tools(dataset_cache: _DatasetCache):
    @tool
    def data_analysis_tool() -> str:
        """Returns the supply chain network dataset (tiers, edges, materials, inventory,
        demand, capacity, profit margins and bill of materials) as JSON. Use it to answer
        questions about the structure of the network or the attributes of its nodes."""
        return json.dumps(dataset_cache.get())

    @tool
    def optimization_tool(disrupted: list[str], ttr: float) -> str:
        """Runs the stress-test optimization for a disruption scenario and returns the
        results as JSON. It solves the time-to-recover (TTR) model without and with the
        disruption, and the time-to-survive (TTS) model with the disruption.

        Args:
            disrupted: IDs of the disrupted nodes (tier 2 or tier 3 suppliers, e.g. ["T2_8"]).
            ttr: Time to recover of the disruption, in time units (e.g. weeks).
        """
        return json.dumps(run_stress_test(dataset_cache.get(), disrupted, ttr))

    return [data_analysis_tool, optimization_tool]


def _text_content(content: Any) -> str:
    """Normalize message content (string or list of content blocks) to plain text."""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "".join(b.get("text", "") for b in content if isinstance(b, dict) and b.get("type") == "text")
    return str(content or "")


def _to_dict(message: BaseMessage) -> dict[str, Any]:
    """Convert a LangChain message to the OpenAI-style dict streamed to clients."""
    if isinstance(message, ToolMessage):
        return {"role": "tool", "content": _text_content(message.content),
                "tool_call_id": message.tool_call_id, "name": message.name}
    out: dict[str, Any] = {"role": "assistant", "content": _text_content(message.content)}
    if isinstance(message, AIMessage) and message.tool_calls:
        out["tool_calls"] = [
            {"id": c["id"], "type": "function",
             "function": {"name": c["name"], "arguments": json.dumps(c["args"])}}
            for c in message.tool_calls
        ]
    return out


class SupplyChainAgent:
    """LangGraph agent with a data tool and an optimization tool."""

    def __init__(
        self,
        llm_endpoint: Optional[str] = None,
        volume: Optional[str] = None,
        max_tokens: int = 10000,
        client: Optional[WorkspaceClient] = None,
        llm: Any = None,
    ):
        self.client = client or WorkspaceClient()
        self.llm_endpoint = llm_endpoint or os.getenv("LLM_ENDPOINT") or DEFAULT_LLM_ENDPOINT
        self.volume = volume or os.getenv("OPERATIONAL_VOLUME") or DEFAULT_VOLUME
        self.dataset = _DatasetCache(self.client, self.volume)
        self.tools = _build_tools(self.dataset)
        self.llm = llm or ChatOpenAI(
            model=self.llm_endpoint,
            base_url=f"{self.client.config.host.rstrip('/')}/serving-endpoints",
            api_key="unused",  # replaced per request by _DatabricksAuth
            http_client=httpx.Client(auth=_DatabricksAuth(self.client), timeout=300),
            max_tokens=max_tokens,
        )
        self.graph = self._build_graph()

    def _build_graph(self):
        llm_with_tools = self.llm.bind_tools(self.tools)

        def call_model(state: MessagesState):
            response = llm_with_tools.invoke([SystemMessage(SYSTEM_PROMPT), *state["messages"]])
            return {"messages": [response]}

        graph = StateGraph(MessagesState)
        graph.add_node("agent", call_model)
        graph.add_node("tools", ToolNode(self.tools))
        graph.add_edge(START, "agent")
        graph.add_conditional_edges("agent", tools_condition, {"tools": "tools", END: END})
        graph.add_edge("tools", "agent")
        return graph.compile()

    def stream(self, messages: list[dict[str, str]]) -> Iterator[dict[str, Any]]:
        """Run the agent and yield each new assistant/tool message as an OpenAI-style dict."""
        history = [{"role": m["role"], "content": m["content"]} for m in messages]
        for update in self.graph.stream({"messages": history}, stream_mode="updates"):
            for node_output in update.values():
                for message in node_output.get("messages", []):
                    yield _to_dict(message)

    @mlflow.trace(name="SupplyChainAgent", span_type="AGENT")
    def invoke(self, messages: list[dict[str, str]]) -> dict[str, Any]:
        """Run the agent to completion. Returns all new messages and the final answer."""
        new_messages = list(self.stream(messages))
        final = next((m["content"] for m in reversed(new_messages)
                      if m["role"] == "assistant" and not m.get("tool_calls")), "")
        return {"messages": new_messages, "content": final}


# Trace LangGraph/LangChain calls (LLM calls, tool calls) to the active MLflow experiment.
mlflow.langchain.autolog()
