import json

from agent.supply_chain_agent import SupplyChainAgent
from fake_llm import ScriptedChatModel


def make_agent(fake_client, small_dataset):
    node = small_dataset["tier2"][0]
    return SupplyChainAgent(client=fake_client, volume="cat.sch.vol",
                            llm=ScriptedChatModel(node=node)), node


def test_dataset_path_built_from_volume(fake_client, small_dataset):
    agent, _ = make_agent(fake_client, small_dataset)
    assert agent.dataset.path == "/Volumes/cat/sch/vol/dataset_small.json"


def test_agent_calls_optimization_tool_and_answers(fake_client, small_dataset):
    agent, node = make_agent(fake_client, small_dataset)
    messages = list(agent.stream([{"role": "user", "content": f"What if {node} fails for 4 weeks?"}]))

    roles = [m["role"] for m in messages]
    assert roles == ["assistant", "tool", "assistant"]
    call = messages[0]["tool_calls"][0]["function"]
    assert call["name"] == "optimization_tool"
    assert json.loads(call["arguments"]) == {"disrupted": [node], "ttr": 4}

    tool_result = json.loads(messages[1]["content"])
    assert tool_result["disrupted"] == [node]
    assert "tts" in tool_result
    assert messages[2]["content"] == f"Analysis complete for {node}."


def test_invoke_returns_final_answer(fake_client, small_dataset):
    agent, node = make_agent(fake_client, small_dataset)
    result = agent.invoke([{"role": "user", "content": "hi"}])
    assert result["content"] == f"Analysis complete for {node}."


def test_volume_path_accepts_both_forms():
    import pytest
    from agent.supply_chain_agent import volume_path
    assert volume_path("c.s.v") == "/Volumes/c/s/v"
    assert volume_path("/Volumes/c/s/v/") == "/Volumes/c/s/v"
    with pytest.raises(ValueError):
        volume_path("just-a-name")
