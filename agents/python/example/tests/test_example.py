from snw_example_agent.main import scenario_of


def test_scenario_of() -> None:
    assert scenario_of("scenario:slow\nrest") == "slow"
    assert scenario_of("hello") == "echo"
