from __future__ import annotations

import copy
import json
import os
import re
import hashlib
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .paths import CONF_DIR, resolve_agent_path
from apps.workspace import project_scope
from apps.workspace.config_layers import ConfigSource, EffectiveConfig, load_document
from apps.workspace.config_store import load_config


MODEL_CONFIG_PATH = resolve_agent_path("configs/knowledge-models.yaml")
DEFAULT_MODEL_CONFIG_PATH = MODEL_CONFIG_PATH
MODEL_PROFILE_ENV = "WB_KNOWLEDGE_MODEL_PROFILE"
DEFAULT_MODEL_PROFILE = "medium"
REQUIRED_MODEL_PROFILES = frozenset({"medium", "high"})
MODEL_KEY_BY_RUNTIME = {
    "ocr_det": "ocr_detector",
    "ocr_rec": "ocr_recognizer",
    "ocr_cls": "ocr_classifier",
    "vision": "vision",
    "embedding": "embedding",
    "audio_transcript": "audio_transcript",
    "reranker": "reranker",
}
REQUIRED_MODELS = frozenset(MODEL_KEY_BY_RUNTIME.values())
MODEL_TYPES = {
    "vision": "vision-language",
    "embedding": "sentence-transformer",
    "audio_transcript": "faster-whisper",
    "reranker": "cross-encoder",
}
ENV_FIELDS: tuple[tuple[str, tuple[str, ...], str], ...] = (
    ("WB_KNOWLEDGE_MODEL_CACHE_DIR", ("storage", "model_cache_dir"), "string"),
    ("WB_KNOWLEDGE_OCR_ENGINE", ("processing", "ocr", "engine"), "string"),
    ("WB_KNOWLEDGE_OCR_LANGUAGE", ("processing", "ocr", "language"), "string"),
    ("WB_KNOWLEDGE_AUDIO_TRANSCRIPT_DEVICE", ("processing", "audio_transcript", "device"), "string"),
    ("WB_KNOWLEDGE_AUDIO_TRANSCRIPT_LANGUAGE", ("processing", "audio_transcript", "language"), "string"),
    ("WB_KNOWLEDGE_RERANKER_DEVICE", ("retrieval", "reranker", "device"), "string"),
    ("WB_KNOWLEDGE_HF_ENDPOINT", ("retrieval", "reranker", "hf_endpoint"), "string"),
    ("WB_KNOWLEDGE_HF_DISABLE_XET", ("retrieval", "reranker", "disable_xet"), "boolean"),
    ("WB_KNOWLEDGE_VECTOR_LOCAL_FILES_ONLY", ("retrieval", "vector", "local_files_only"), "boolean"),
    ("WB_KNOWLEDGE_RERANKER_LOCAL_FILES_ONLY", ("retrieval", "reranker", "local_files_only"), "boolean"),
)
MODEL_OPTION_PATHS = {
    "ocr_det": ("processing", "ocr"),
    "ocr_rec": ("processing", "ocr"),
    "ocr_cls": ("processing", "ocr"),
    "vision": ("processing", "vision"),
    "audio_transcript": ("processing", "audio_transcript"),
    "embedding": ("retrieval", "vector"),
    "reranker": ("retrieval", "reranker"),
}
@dataclass(frozen=True)
class MappingRule:
    path: Path
    source: str
    domain: str
    provider: str
    readonly: bool = True


def _validated_word_list(path: Path, *, label: str) -> list[str]:
    if not path.is_file():
        raise ValueError(f"knowledge {label} file not found: {path}")
    words = [
        line.strip()
        for line in path.read_text(encoding="utf-8").splitlines()
        if line.strip() and not line.lstrip().startswith("#")
    ]
    seen: set[str] = set()
    duplicates: list[str] = []
    for word in words:
        key = word.casefold()
        if key in seen and word not in duplicates:
            duplicates.append(word)
        seen.add(key)
    if duplicates:
        raise ValueError(f"duplicate knowledge {label} entries: {duplicates}")
    return words


def _validate_model_profiles(payload: dict[str, Any], *, path: Path) -> dict[str, dict[str, Any]]:
    profile_names = set(payload)
    if profile_names != REQUIRED_MODEL_PROFILES:
        missing = sorted(REQUIRED_MODEL_PROFILES - profile_names)
        extra = sorted(profile_names - REQUIRED_MODEL_PROFILES)
        raise ValueError(f"invalid knowledge model profiles {path}: missing={missing}, extra={extra}")

    expected_fields = REQUIRED_MODELS | {"enabled"}
    profiles: dict[str, dict[str, Any]] = {}
    for profile_name, raw in payload.items():
        if not isinstance(raw, dict):
            raise ValueError(f"knowledge model profile must be an object: {path}:{profile_name}")
        fields = set(raw)
        if fields != expected_fields:
            missing = sorted(expected_fields - fields)
            extra = sorted(fields - expected_fields)
            raise ValueError(
                f"invalid knowledge model profile {path}:{profile_name}: missing={missing}, extra={extra}"
            )

        raw_enabled = raw.get("enabled")
        if not isinstance(raw_enabled, list) or not all(
            isinstance(name, str) and name.strip() for name in raw_enabled
        ):
            raise ValueError(f"knowledge model profile enabled must be a model-name list: {path}:{profile_name}")
        enabled = [name.strip() for name in raw_enabled]
        duplicates = sorted({name for name in enabled if enabled.count(name) > 1})
        unknown = sorted(set(enabled) - REQUIRED_MODELS)
        if duplicates or unknown:
            raise ValueError(
                f"invalid enabled models in {path}:{profile_name}: duplicates={duplicates}, unknown={unknown}"
            )
        if ("ocr_detector" in enabled) != ("ocr_recognizer" in enabled):
            raise ValueError(
                f"OCR detector and recognizer must be enabled together: {path}:{profile_name}"
            )

        profile: dict[str, Any] = {"enabled": enabled}
        for model_name in sorted(REQUIRED_MODELS):
            selector = raw.get(model_name)
            if not isinstance(selector, str) or not selector.strip():
                raise ValueError(
                    f"knowledge model name must be a non-empty string: {path}:{profile_name}:{model_name}"
                )
            profile[model_name] = selector.strip()
        profiles[profile_name] = profile
    return profiles


def model_config_path() -> Path:
    return MODEL_CONFIG_PATH


def model_profiles() -> dict[str, dict[str, Any]]:
    if not MODEL_CONFIG_PATH.is_file():
        raise ValueError(f"knowledge model config not found: {MODEL_CONFIG_PATH}")
    payload = (
        load_config("knowledge-models").data
        if MODEL_CONFIG_PATH == DEFAULT_MODEL_CONFIG_PATH
        else load_document(MODEL_CONFIG_PATH)
    )
    raw_profiles = {
        name: payload.get(name)
        for name in sorted(REQUIRED_MODEL_PROFILES)
    }
    profiles = _validate_model_profiles(raw_profiles, path=MODEL_CONFIG_PATH)
    if str(payload.get("profile") or "").strip().lower() == "custom":
        custom = {
            key: document.data.get(key)
            for key in REQUIRED_MODELS | {"enabled"}
        }
        profiles["custom"] = _validate_model_profiles(
            {"medium": custom, "high": raw_profiles["high"]},
            path=MODEL_CONFIG_PATH,
        )["medium"]
    return profiles


def layered_runtime_config() -> EffectiveConfig:
    project_id = project_scope.active_project_id()
    if project_id == "all":
        project_id = None
    loaded = load_config("knowledge")
    sources = tuple(
        ConfigSource(
            layer="local" if "configs/local/" in str(path) else "tracked",
            path=project_scope.display_path(path),
            sha256=hashlib.sha256(path.read_bytes()).hexdigest(),
        )
        for path in loaded.sources
    )
    return EffectiveConfig(owner="knowledge", project_id=project_id, data=loaded.data, sources=sources)


def model_profile(profile: str | None = None) -> str:
    configured_profile = str(layered_runtime_config().data.get("profile") or "").strip()
    model_document = load_config("knowledge-models").data
    model_default = str(model_document.get("profile") or "").strip()
    selected = str(
        profile
        or os.environ.get(MODEL_PROFILE_ENV)
        or project_scope.dotenv_value(MODEL_PROFILE_ENV)
        or model_default
        or configured_profile
        or DEFAULT_MODEL_PROFILE
    ).strip().lower()
    available_profiles = set(model_profiles())
    if selected not in available_profiles:
        allowed = ", ".join(sorted(available_profiles))
        raise ValueError(f"invalid knowledge model profile: {selected}; expected one of: {allowed}")
    return selected


def model_registry(profile: str | None = None) -> dict[str, dict[str, Any]]:
    selected = model_profile(profile)
    configured = model_profiles()[selected]
    enabled = set(configured["enabled"])
    return {
        name: {
            "name": configured[name],
            "enabled": name in enabled,
        }
        for name in sorted(REQUIRED_MODELS)
    }


def _runtime_model(name: str, registry: dict[str, dict[str, Any]]) -> dict[str, Any]:
    config_key = MODEL_KEY_BY_RUNTIME.get(name)
    if config_key is None:
        raise KeyError(f"unknown knowledge model consumer: {name}")
    configured = registry.get(config_key)
    if not isinstance(configured, dict):
        raise KeyError(f"knowledge model is not configured: {config_key}")
    selector = str(configured.get("name") or "").strip()
    enabled = configured.get("enabled")
    if not selector or not isinstance(enabled, bool):
        raise ValueError(f"invalid knowledge model config: {config_key}")
    if name.startswith("ocr_"):
        version, separator, model_type = selector.rpartition("-")
        if not separator or not version or not model_type:
            raise ValueError(f"invalid OCR model selector: {config_key}={selector}")
    else:
        version = selector
        model_type = MODEL_TYPES[name]
    return {
        "version": version,
        "enabled": enabled,
        "type": model_type,
    }


def configured_model(config: dict[str, Any], name: str) -> dict[str, Any]:
    models = config.get("models", {}) if isinstance(config.get("models"), dict) else {}
    registry = {
        key: dict(value)
        for key, value in models.items()
        if isinstance(value, dict)
    }
    return _runtime_model(name, registry)


def effective_model_settings(config: dict[str, Any], name: str) -> dict[str, Any]:
    parent_name, section_name = MODEL_OPTION_PATHS[name]
    parent = config.get(parent_name, {}) if isinstance(config.get(parent_name), dict) else {}
    options = parent.get(section_name, {}) if isinstance(parent.get(section_name), dict) else {}
    settings = {**options, **configured_model(config, name)}
    cache_dirs = model_cache_dirs(config)
    if name in cache_dirs:
        settings["cache_dir"] = str(cache_dirs[name])
    return settings


def _environment_values() -> dict[str, str]:
    values = {
        name: os.environ[name].strip()
        for name, _, _ in ENV_FIELDS
        if name in os.environ
    }
    if not values.get("WB_KNOWLEDGE_MODEL_CACHE_DIR"):
        legacy_cache = os.environ.get("KNOWLEDGE_RUNTIME_CACHE_DIR", "").strip()
        if legacy_cache:
            values["WB_KNOWLEDGE_MODEL_CACHE_DIR"] = legacy_cache
    return values


def _parse_override(value: str, kind: str, *, name: str) -> Any:
    if kind == "boolean":
        normalized = value.strip().lower()
        if normalized in {"1", "true", "yes", "on"}:
            return True
        if normalized in {"0", "false", "no", "off"}:
            return False
        raise ValueError(f"invalid boolean knowledge env value: {name}")
    return value.strip()


def _set_nested(config: dict[str, Any], path: tuple[str, ...], value: Any) -> None:
    current = config
    for name in path[:-1]:
        child = current.setdefault(name, {})
        if not isinstance(child, dict):
            raise ValueError(f"knowledge env override target must be an object: {'.'.join(path)}")
        current = child
    current[path[-1]] = value


def _apply_env_overrides(config: dict[str, Any]) -> dict[str, Any]:
    values = _environment_values()
    data = copy.deepcopy(config)
    for name, path, kind in ENV_FIELDS:
        raw = values.get(name, "").strip()
        if raw:
            _set_nested(data, path, _parse_override(raw, kind, name=name))
    cache_root = values.get("WB_KNOWLEDGE_MODEL_CACHE_DIR", "").strip()
    if cache_root:
        data["storage"]["model_cache_dir"] = str(resolve_agent_path(cache_root))
    return data


def default_config(profile: str | None = None) -> dict[str, Any]:
    selected = model_profile(profile)
    data = copy.deepcopy(layered_runtime_config().data)
    data.pop("profile", None)
    data.pop("sources", None)
    data["model_profile"] = selected
    data["models"] = model_registry(selected)
    return _apply_env_overrides(data)


def model_cache_dirs(config: dict[str, Any] | None = None) -> dict[str, Path]:
    data = config if config is not None else default_config()
    storage = data.get("storage", {}) if isinstance(data.get("storage"), dict) else {}
    cache_root = str(storage.get("model_cache_dir") or ".cache/knowledge/models").strip()
    root = resolve_agent_path(cache_root)
    return {name: root / name for name in ("embedding", "ocr", "reranker")}


def validate_mapping_config(payload: dict[str, Any]) -> None:
    if set(payload) != {"mappings"} or not isinstance(payload.get("mappings"), list):
        raise ValueError("knowledge sources config must only contain a mappings list")
    seen: set[str] = set()
    for index, raw in enumerate(payload["mappings"]):
        if not isinstance(raw, dict):
            raise ValueError(f"domain mapping must be an object: {index}")
        has_path = bool(str(raw.get("path") or "").strip())
        has_project_path = bool(str(raw.get("project") or "").strip() and str(raw.get("knowledge_path") or "").strip())
        if has_path == has_project_path:
            raise ValueError(f"domain mapping requires exactly one target form: {index}")
        expected = {"path", "source", "domain", "provider", "readonly"} if has_path else {
            "project", "knowledge_path", "source", "domain", "provider", "readonly"
        }
        if set(raw) != expected:
            raise ValueError(f"invalid domain mapping fields at {index}: expected={sorted(expected)}, actual={sorted(raw)}")
        if not all(str(raw.get(name) or "").strip() for name in ("source", "domain", "provider")):
            raise ValueError(f"domain mapping source/domain/provider are required: {index}")
        if not isinstance(raw.get("readonly"), bool):
            raise ValueError(f"domain mapping readonly must be boolean: {index}")
        identity = json.dumps(raw, ensure_ascii=False, sort_keys=True)
        if identity in seen:
            raise ValueError(f"duplicate domain mapping: {index}")
        seen.add(identity)


def validate_configuration() -> None:
    data = layered_runtime_config().data
    model_profiles()
    validate_mapping_config({"mappings": data.get("sources")})
    tokenizer = data["retrieval"]["tokenizer"]
    _validated_word_list(resolve_agent_path(tokenizer["user_dict"]), label="tokenizer user dictionary")
    _validated_word_list(resolve_agent_path(tokenizer["stopwords"]), label="stopword")
    for pattern in data["security"]["sensitive_patterns"]:
        re.compile(pattern)


def tokenizer_settings(config: dict[str, Any] | None = None) -> dict[str, Any]:
    data = config if config is not None else default_config()
    retrieval = data.get("retrieval", {}) if isinstance(data.get("retrieval"), dict) else {}
    tokenizer = retrieval.get("tokenizer", {}) if isinstance(retrieval.get("tokenizer"), dict) else {}
    return {
        **tokenizer,
        "user_dict": resolve_agent_path(str(tokenizer.get("user_dict") or "")),
        "stopwords": resolve_agent_path(str(tokenizer.get("stopwords") or "")),
    }


def mapping_rules() -> list[MappingRule]:
    active_project = project_scope.active_project_id()
    if active_project and active_project != "all":
        project = project_scope.get_project(active_project)
        return [
            MappingRule(
                path=reference.path,
                source="reference",
                domain=reference.domain,
                provider=reference.provider,
                readonly=True,
            )
            for reference in project.knowledge_references
        ]

    data = layered_runtime_config().data
    payload = {"mappings": data.get("sources")}
    validate_mapping_config(payload)
    rules: list[MappingRule] = []
    for raw in payload.get("mappings", []):
        path_value = raw.get("path")
        project_id = str(raw.get("project") or "").strip()
        knowledge_path = str(raw.get("knowledge_path") or "").strip()
        if project_id and knowledge_path:
            path = project_scope.get_project(project_id).path("knowledge") / knowledge_path
        elif path_value:
            path = resolve_agent_path(str(path_value))
        else:
            raise ValueError("domain mapping requires path or project + knowledge_path")
        rules.append(
            MappingRule(
                path=path,
                source=str(raw["source"]),
                domain=str(raw["domain"]),
                provider=str(raw.get("provider") or ""),
                readonly=bool(raw.get("readonly", True)),
            )
        )
    return rules
