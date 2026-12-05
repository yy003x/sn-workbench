"""Fixed migration aliases for historical evidence, not a second registry.

Validate the original record/digest before using these aliases for lookup.
New invocations and records use the canonical registered name. Data namespaces
remain stable across the one-time wb to sn migration.
"""

LEGACY_SKILL_IDS = {
    "wb-chat": "sn-chat", "wb-create-skill": "sn-create-skill",
    "wb-knowledge": "sn-knowledge", "wb-finalize": "sn-finalize",
    "wb-learning": "sn-learning", "wb-training": "sn-training",
    "wb-memory": "sn-memory", "wb-model": "sn-model",
    "wb-subagent": "sn-subagent", "wb-rules": "sn-rules",
    "wb-session": "sn-cli-ops", "sn-session": "sn-cli-ops",
    "wb-lifecycle": "sn-lifecycle",
}
DATA_NAMESPACES = {
    "sn-cli-ops": "wb-session",
}


def canonical_skill_id(name: str) -> str:
    return LEGACY_SKILL_IDS.get(name, name)


def data_namespace(name: str) -> str:
    if name in DATA_NAMESPACES:
        return DATA_NAMESPACES[name]
    return next((old for old, current in LEGACY_SKILL_IDS.items() if current == name), name)
