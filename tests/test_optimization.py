from agent.supply_chain_agent import run_stress_test
from scripts import utils


def test_ttr_without_disruption_loses_nothing(small_dataset):
    df = utils.build_and_solve_ttr(small_dataset, [], 5)
    assert str(df["termination_condition"].iloc[0]) == "optimal"
    assert df["lost_profit"].iloc[0] == 0


def test_disruption_never_reduces_lost_profit(small_dataset):
    baseline = utils.build_and_solve_ttr(small_dataset, [], 5)["lost_profit"].iloc[0]
    for node in small_dataset["tier2"][:3] + small_dataset["tier3"][:3]:
        lost = utils.build_and_solve_ttr(small_dataset, [node], 5)["lost_profit"].iloc[0]
        assert lost >= baseline


def test_tts_is_positive(small_dataset):
    df = utils.build_and_solve_tts(small_dataset, [small_dataset["tier2"][0]])
    assert str(df["termination_condition"].iloc[0]) == "optimal"
    assert df["tts"].iloc[0] > 0


def test_run_stress_test_summary(small_dataset):
    node = small_dataset["tier2"][0]
    result = run_stress_test(small_dataset, [node], 4)
    assert result["disrupted"] == [node]
    assert result["lost_profit_with_disruption"] >= result["lost_profit_without_disruption"]
    # Only non-zero decision variables are reported, and the disrupted node produces nothing.
    production = result["optimized_network_with_disruption"].get("u", {})
    assert node not in production
    assert all(v != 0 for v in production.values())


def test_run_stress_test_rejects_unknown_nodes(small_dataset):
    result = run_stress_test(small_dataset, ["T9_99"], 4)
    assert "error" in result
