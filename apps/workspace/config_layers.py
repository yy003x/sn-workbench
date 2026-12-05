"""Workbench YAML 配置解析与兼容合并工具。

共享配置位于 ``configs/<owner>.yaml``，项目差异位于
``configs/projects/<project>.yaml`` 的 owner section，本机覆盖位于
``configs/local/<owner>.yaml``。环境变量与 CLI override 由 owner 显式传入。
JSON 解析仅保留给 schema、manifest 和测试数据等机器数据。
"""
from __future__ import annotations

import copy
import hashlib
import json
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Mapping

from apps.workspace.paths import WB_ROOT, display_path
from apps.workspace.yaml_lite import load_yaml as load_yaml_lite

try:
    import yaml
except ImportError:  # pragma: no cover - validate.sh 环境安装 PyYAML。
    yaml = None  # type: ignore[assignment]


_OWNER_RE = re.compile(r"^[a-z][a-z0-9-]*$")


class ConfigLayerError(ValueError):
    """配置层路径、格式、字段或合并语义不符合契约。"""


@dataclass(frozen=True)
class ConfigSource:
    layer: str
    path: str
    sha256: str

    def as_dict(self) -> dict[str, str]:
        return {"layer": self.layer, "path": self.path, "sha256": self.sha256}


@dataclass(frozen=True)
class EffectiveConfig:
    owner: str
    project_id: str | None
    data: dict[str, Any]
    sources: tuple[ConfigSource, ...]

    def as_dict(self) -> dict[str, Any]:
        return {
            "owner": self.owner,
            "project_id": self.project_id,
            "config": copy.deepcopy(self.data),
            "sources": [source.as_dict() for source in self.sources],
        }


def _digest_bytes(content: bytes) -> str:
    return hashlib.sha256(content).hexdigest()


def _digest_value(value: Mapping[str, Any]) -> str:
    content = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()
    return _digest_bytes(content)


def _reject_null(value: Any, *, path: str) -> None:
    if value is None:
        raise ConfigLayerError(f"{path}: null is not allowed")
    if isinstance(value, dict):
        for key, item in value.items():
            _reject_null(item, path=f"{path}.{key}")
    elif isinstance(value, list):
        for index, item in enumerate(value):
            _reject_null(item, path=f"{path}[{index}]")


def _load_yaml(path: Path, content: str) -> Any:
    if yaml is None:
        return load_yaml_lite(path)

    class UniqueKeyLoader(yaml.SafeLoader):
        pass

    def construct_mapping(loader: UniqueKeyLoader, node: Any, deep: bool = False) -> dict[Any, Any]:
        keys: set[Any] = set()
        for key_node, _ in node.value:
            key = loader.construct_object(key_node, deep=deep)
            try:
                duplicate = key in keys
            except TypeError as exc:
                raise ConfigLayerError(f"{display_path(path)}: YAML key must be scalar") from exc
            if duplicate:
                raise ConfigLayerError(f"{display_path(path)}: duplicate YAML key: {key}")
            keys.add(key)
        return yaml.SafeLoader.construct_mapping(loader, node, deep=deep)

    UniqueKeyLoader.add_constructor(
        yaml.resolver.BaseResolver.DEFAULT_MAPPING_TAG,
        construct_mapping,
    )
    return yaml.load(content, Loader=UniqueKeyLoader)


def load_document(path: str | Path) -> dict[str, Any]:
    source = Path(path)
    try:
        content = source.read_text(encoding="utf-8")
    except FileNotFoundError as exc:
        raise ConfigLayerError(f"config file not found: {display_path(source)}") from exc
    try:
        if source.suffix == ".json":
            payload = json.loads(content)
        elif source.suffix in {".yaml", ".yml"}:
            payload = _load_yaml(source, content)
        else:
            raise ConfigLayerError(
                f"unsupported runtime config format: {display_path(source)}; expected JSON or YAML"
            )
    except ConfigLayerError:
        raise
    except (json.JSONDecodeError, ValueError) as exc:
        raise ConfigLayerError(f"invalid config file {display_path(source)}: {exc}") from exc
    except Exception as exc:
        if yaml is None or not isinstance(exc, yaml.YAMLError):
            raise
        raise ConfigLayerError(f"invalid config file {display_path(source)}: {exc}") from exc
    if not isinstance(payload, dict):
        raise ConfigLayerError(f"config root must be object: {display_path(source)}")
    return payload


def _same_type(base: Any, override: Any) -> bool:
    if isinstance(base, bool) or isinstance(override, bool):
        return isinstance(base, bool) and isinstance(override, bool)
    if isinstance(base, (int, float)) and isinstance(override, (int, float)):
        return True
    return type(base) is type(override)


def merge_override(base: dict[str, Any], override: Mapping[str, Any], *, layer: str) -> dict[str, Any]:
    """严格合并一层：object 递归，array/scalar 整体替换，禁止新增字段。"""

    result = copy.deepcopy(base)
    for key, value in override.items():
        path = f"{layer}.{key}"
        if value is None:
            raise ConfigLayerError(f"{path}: null is not allowed")
        if key not in base:
            raise ConfigLayerError(f"{path}: unknown config key")
        base_value = base[key]
        if isinstance(base_value, dict):
            if not isinstance(value, Mapping):
                raise ConfigLayerError(f"{path}: expected object")
            result[key] = merge_override(base_value, value, layer=path)
            continue
        if not _same_type(base_value, value):
            raise ConfigLayerError(
                f"{path}: type mismatch; expected {type(base_value).__name__}, got {type(value).__name__}"
            )
        result[key] = copy.deepcopy(value)
    _reject_null(result, path=layer)
    return result


def _file_source(layer: str, path: Path) -> ConfigSource:
    return ConfigSource(
        layer=layer,
        path=display_path(path),
        sha256=_digest_bytes(path.read_bytes()),
    )


def _mapping_source(layer: str, value: Mapping[str, Any]) -> ConfigSource:
    return ConfigSource(layer=layer, path=f"<{layer}>", sha256=_digest_value(value))


def default_paths(
    owner: str,
    *,
    project_id: str | None = None,
    root: Path = WB_ROOT,
) -> tuple[Path, Path, Path | None]:
    if not _OWNER_RE.fullmatch(owner):
        raise ConfigLayerError(f"invalid config owner: {owner}")
    if project_id == "all":
        raise ConfigLayerError("project_id=all must resolve each project independently")
    shared_config = root / "configs" / f"{owner}.yaml"
    local_config = root / "configs" / "local" / f"{owner}.yaml"
    project_config = root / "configs" / "projects" / f"{project_id}.yaml" if project_id else None
    return shared_config, local_config, project_config


def load_effective_config(
    owner: str,
    *,
    project_id: str | None = None,
    root: Path = WB_ROOT,
    app_base_path: Path | None = None,
    global_path: Path | None = None,
    project_path: Path | None = None,
    environment_override: Mapping[str, Any] | None = None,
    cli_override: Mapping[str, Any] | None = None,
) -> EffectiveConfig:
    """按 shared < project < local < environment < CLI 解析有效配置。

    ``app_base_path`` 与 ``global_path`` 参数名为兼容旧调用保留，语义分别是
    shared YAML 与 local YAML；新代码应优先使用 :mod:`apps.workspace.config_store`。
    """

    default_base, default_global, default_project = default_paths(owner, project_id=project_id, root=root)
    shared_config = app_base_path or default_base
    local_config = global_path or default_global
    project_config = project_path if project_path is not None else default_project

    data = load_document(shared_config)
    sources: list[ConfigSource] = [_file_source("shared", shared_config)]
    if project_config is not None and project_config.is_file():
        project_document = load_document(project_config)
        section_name = owner.replace("-", "_")
        project_override = project_document.get(section_name)
        if project_override is not None:
            if not isinstance(project_override, Mapping):
                raise ConfigLayerError(
                    f"{display_path(project_config)}.{section_name}: expected object"
                )
            data = merge_override(data, project_override, layer="project")
            sources.append(_file_source("project", project_config))
    for layer, path in (("local", local_config),):
        if path is None or not path.is_file():
            continue
        override = load_document(path)
        data = merge_override(data, override, layer=layer)
        sources.append(_file_source(layer, path))
    for layer, override in (("environment", environment_override), ("cli", cli_override)):
        if not override:
            continue
        _reject_null(override, path=layer)
        data = merge_override(data, override, layer=layer)
        sources.append(_mapping_source(layer, override))
    return EffectiveConfig(
        owner=owner,
        project_id=project_id,
        data=data,
        sources=tuple(sources),
    )
