import json

import pytest
from fastapi.testclient import TestClient

from agent.supply_chain_agent import SupplyChainAgent
from fake_llm import ScriptedChatModel

USER_HEADERS = {"X-Forwarded-Email": "analyst@example.com", "X-Forwarded-User": "user-1"}


@pytest.fixture
def client(tmp_path, monkeypatch, fake_client, small_dataset):
    for var in ("PGHOST", "LAKEBASE_ENDPOINT", "MLFLOW_EXPERIMENT_ID"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.chdir(tmp_path)  # SQLite file lands in the temp dir

    import agent.supply_chain_agent as agent_module
    node = small_dataset["tier2"][0]
    monkeypatch.setattr(
        agent_module, "SupplyChainAgent",
        lambda **kw: SupplyChainAgent(client=fake_client, volume="cat.sch.vol",
                                      llm=ScriptedChatModel(node=node)))

    from frontend_application.main import app
    with TestClient(app) as c:
        yield c


def parse_sse(body: str):
    return [json.loads(line[6:]) for line in body.splitlines()
            if line.startswith("data: ") and line[6:] not in ("", "{}")]


def test_health_and_config(client):
    assert client.get("/chat-api/health").json()["database"] == "sqlite"
    assert client.get("/chat-api/config").json()["serving_endpoint_name"]


def test_user_info_from_forwarded_headers(client):
    info = client.get("/chat-api/user-info", headers=USER_HEADERS).json()
    assert info["email"] == "analyst@example.com"
    assert info["user_id"] == "user-1"


def test_chat_streams_agent_and_persists_history(client, small_dataset):
    node = small_dataset["tier2"][0]
    response = client.post("/chat-api/chat", headers=USER_HEADERS,
                           json={"content": f"What if {node} fails?", "session_id": "s1"})
    assert response.status_code == 200
    events = parse_sse(response.text)
    final = events[-1]
    assert "TOOL_START" in final["content"] and "TOOL_RESPONSE_START" in final["content"]
    assert final["content"].endswith(f"Analysis complete for {node}.")
    assert final["tool_calls"][0]["function"]["name"] == "optimization_tool"

    sessions = client.get("/chat-api/chats", headers=USER_HEADERS).json()["sessions"]
    assert len(sessions) == 1
    assert [m["role"] for m in sessions[0]["messages"]] == ["user", "assistant"]

    message_id = sessions[0]["messages"][1]["message_id"]
    rated = client.post("/chat-api/rate-message", headers=USER_HEADERS,
                        json={"message_id": message_id, "session_id": "s1", "rating": "up"})
    assert rated.status_code == 200
    feedback = client.post("/chat-api/feedback", headers=USER_HEADERS,
                           json={"message_id": message_id, "session_id": "s1", "rating": "down"})
    assert feedback.json()["success"] is True

    assert client.delete("/chat-api/sessions/s1", headers=USER_HEADERS).status_code == 200
    assert client.get("/chat-api/chats", headers=USER_HEADERS).json()["sessions"] == []
