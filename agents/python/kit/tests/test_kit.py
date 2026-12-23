import snw_agent_kit


def test_protocol_version() -> None:
    assert snw_agent_kit.ACP_PROTOCOL_VERSION == 1
