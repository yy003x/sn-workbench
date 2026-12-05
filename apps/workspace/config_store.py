"""Workbench 人维护 YAML 配置加载入口。

团队默认配置位于 ``configs/*.yaml``，可选本机覆盖位于
``configs/local/*.yaml``。本机文件只覆盖同名配置，不参与 Git。
JSON 仅用于 schema、manifest、模板和运行数据。
"""
from __future__ import annotations

import copy
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from apps.workspace.paths import WB_ROOT, display_path
from apps.workspace.yaml_lite import load_yaml as load_yaml_lite

try:
    import yaml
except ImportError:  # pragma: no cover - repository runtime installs PyYAML.
    yaml = None  # type: ignore[assignment]


CONFIG_ROOT = WB_ROOT / "configs"
LOCAL_CONFIG_ROOT = CONFIG_ROOT / "local"
MACHINE_CONFIG_ROOTS = {
    "environment": WB_ROOT / "apps" / "workspace" / "conf" / "environment.yaml",
    "managers": WB_ROOT / "apps" / "workspace" / "conf" / "managers.yaml",
    "lifecycle": WB_ROOT / "apps" / "workspace" / "conf" / "lifecycle.yaml",
    "workspace": WB_ROOT / "apps" / "workspace" / "conf" / "workspace.yaml",
    "runtime": WB_ROOT / "apps" / "agent" / "conf" / "runtime.yaml",
    "skill-routing": WB_ROOT / "apps" / "agent" / "conf" / "skill-routing.yaml",
    "validation-selection": WB_ROOT
    / "apps"
    / "agent"
    / "conf"
    / "validation-selection.yaml",
}
_CONFIG_NAME_RE = re.compile(r"^[a-z][a-z0-9-]*(?:/[a-z][a-z0-9-]*)*$")


class ConfigStoreError(ValueError):
    """集中配置路径或内容不符合最小加载契约。"""


@dataclass(frozen=True)
class LoadedConfig:
    data: dict[str, Any]
    sources: tuple[Path, ...]


def _config_path(name: str, *, local: bool = False) -> Path:
    normalized = str(name).removesuffix(".yaml").strip("/")
    if not _CONFIG_NAME_RE.fullmatch(normalized):
        raise ConfigStoreError(f"invalid config name: {name}")
    root = LOCAL_CONFIG_ROOT if local else CONFIG_ROOT
    return root / f"{normalized}.yaml"


def _deep_merge(base: dict[str, Any], override: dict[str, Any]) -> dict[str, Any]:
    result = copy.deepcopy(base)
    for key, value in override.items():
        if isinstance(value, dict) and isinstance(result.get(key), dict):
            result[key] = _deep_merge(result[key], value)
        else:
            result[key] = copy.deepcopy(value)
    return result


def _load_yaml(path: Path) -> dict[str, Any]:
    try:
        payload = yaml.safe_load(path.read_text(encoding="utf-8")) if yaml is not None else load_yaml_lite(path)
    except FileNotFoundError:
        raise
    except Exception as exc:  # noqa: BLE001 - PyYAML parser errors vary by version.
        raise ConfigStoreError(f"invalid YAML {display_path(path)}: {exc}") from exc
    payload = payload or {}
    if not isinstance(payload, dict):
        raise ConfigStoreError(f"config root must be an object: {display_path(path)}")
    return payload


def load_config(name: str, *, include_local: bool = True) -> LoadedConfig:
    """读取一个 tracked YAML，并可叠加唯一的本机 YAML。"""

    tracked_path = _config_path(name)
    if tracked_path == CONFIG_ROOT / "skills.yaml":
        # Registration has no local override. All consumers see one resolved view.
        return load_skill_registry(tracked_path)
    try:
        data = _load_yaml(tracked_path)
    except Exception as exc:  # noqa: BLE001 - 对外统一配置入口错误。
        raise ConfigStoreError(f"unable to load config {display_path(tracked_path)}: {exc}") from exc
    sources = [tracked_path]

    if include_local:
        local_path = _config_path(name, local=True)
        if local_path.is_file():
            try:
                local = _load_yaml(local_path)
            except Exception as exc:  # noqa: BLE001 - 对外统一配置入口错误。
                raise ConfigStoreError(f"unable to load local config {display_path(local_path)}: {exc}") from exc
            data = _deep_merge(data, local)
            sources.append(local_path)

    return LoadedConfig(data=data, sources=tuple(sources))


def _skill_document(path: Path, root: Path, overrides: dict[str, str]) -> dict[str, Any]:
    """Read a registration document without silently accepting duplicate YAML keys."""
    relative = path.relative_to(root).as_posix()
    if path.is_symlink():
        raise ConfigStoreError(f"Skill config must not be a symlink: {relative}")
    text = overrides.get(relative)
    if text is None:
        text = path.read_text(encoding="utf-8")
    if yaml is None:
        raise ConfigStoreError("Skill config composition requires PyYAML")

    class UniqueLoader(yaml.SafeLoader):
        def compose_node(self, parent, index):
            if self.check_event(yaml.AliasEvent):
                raise ConfigStoreError(f"YAML aliases are not supported in Skill configs: {relative}")
            return super().compose_node(parent, index)

    def mapping(loader, node, deep=False):
        result = {}
        for key_node, value_node in node.value:
            key = loader.construct_object(key_node, deep=deep)
            if not isinstance(key, str) or key in result:
                raise ConfigStoreError(f"duplicate or non-string key in {relative}: {key!r}")
            result[key] = loader.construct_object(value_node, deep=deep)
        return result

    UniqueLoader.add_constructor(yaml.resolver.BaseResolver.DEFAULT_MAPPING_TAG, mapping)
    try:
        payload = yaml.load(text, Loader=UniqueLoader)
    except yaml.YAMLError as exc:
        raise ConfigStoreError(f"invalid Skill YAML {relative}: {exc}") from exc
    if not isinstance(payload, dict):
        raise ConfigStoreError(f"Skill config root must be an object: {relative}")
    return payload


def _skill_config_path(root: Path, value: Any) -> Path:
    if not isinstance(value, str) or not value or "\\" in value:
        raise ConfigStoreError("config_sources requires explicit repo-relative YAML paths")
    relative = Path(value)
    if relative.is_absolute() or any(part in {".", ".."} for part in relative.parts) or relative.as_posix() != value:
        raise ConfigStoreError(f"invalid Skill config path: {value}")
    parts = relative.parts
    allowed = (
        len(parts) == 2 and parts[0] == "configs"
        or len(parts) == 3 and parts[1] == "confs"
        or len(parts) == 5 and parts[0] == "skills" and parts[1] in {"public", "internal"} and parts[3] == "config"
        or len(parts) == 5 and parts[1] == "skills" and parts[3] == "config"
    )
    if not allowed or relative.suffix != ".yaml":
        raise ConfigStoreError(f"unsupported Skill config location: {value}")
    if parts[0] not in {"configs", "skills"} and not (root / "configs" / "projects" / f"{parts[0]}.yaml").is_file():
        raise ConfigStoreError(f"unregistered project config: {value}")
    path = root
    for part in parts:
        path = path / part
        if path.is_symlink():
            raise ConfigStoreError(f"Skill config path contains symlink: {value}")
    return path


def _merge_skill_config(target: dict, incoming: dict, *, location: str = "") -> None:
    for key, value in incoming.items():
        field = f"{location}.{key}" if location else key
        if key not in target:
            target[key] = copy.deepcopy(value)
        elif isinstance(target[key], dict) and isinstance(value, dict) and location != "skills":
            _merge_skill_config(target[key], value, location=field)
        else:
            raise ConfigStoreError(f"duplicate Skill config field: {field}")


def load_skill_registry(path: Path | None = None, *, overrides: dict[str, str] | None = None) -> LoadedConfig:
    """Compose explicitly listed config fragments; no glob discovery, overrides or nested includes.

    The returned v4 view preserves every existing consumer's contract. Shared
    paths only replace data coordinates; per-Skill read/write declarations remain separate.
    Inline documents remain supported for isolated callers and test fixtures.
    """
    path = Path(path or CONFIG_ROOT / "skills.yaml").absolute()
    root = path.parent.parent
    overrides = overrides or {}
    payload = _skill_document(path, root, overrides)
    if set(payload) - {"schema_version", "config_sources", "shared_paths", "skills", "control_plane"}:
        raise ConfigStoreError("unknown Skill registry root fields")
    for field in ("skills", "control_plane", "shared_paths"):
        if field in payload and not isinstance(payload[field], dict):
            raise ConfigStoreError(f"Skill registry {field} must be an object")
    references = payload.pop("config_sources", [])
    if not isinstance(references, list) or any(not isinstance(x, str) for x in references) or len(set(references)) != len(references):
        raise ConfigStoreError("config_sources must be a unique array of paths")
    sources = [path]
    for value in references:
        fragment_path = _skill_config_path(root, value)
        fragment = _skill_document(fragment_path, root, overrides)
        if not fragment or set(fragment) - {"skills", "control_plane", "shared_paths"}:
            raise ConfigStoreError(f"invalid Skill config fragment keys: {value}")
        for field in fragment:
            if not isinstance(fragment[field], dict):
                raise ConfigStoreError(f"fragment {field} must be an object: {value}")
        fragment_skills = fragment.get("skills", {})
        if not isinstance(fragment_skills, dict):
            raise ConfigStoreError(f"fragment skills must be an object: {value}")
        parts = Path(value).parts
        if len(parts) == 5 and set(fragment_skills) != {parts[2]}:
            raise ConfigStoreError(f"Skill-local config must own exactly {parts[2]}: {value}")
        if len(parts) == 5:
            item = fragment_skills[parts[2]]
            structure = item.get("structure", {}) if isinstance(item, dict) else {}
            expected_scope = {"public": "public", "internal": "workbench"}.get(parts[1]) if parts[0] == "skills" else "project"
            if not isinstance(structure, dict) or structure.get("scope") != expected_scope or (expected_scope == "project" and structure.get("project") != parts[0]):
                raise ConfigStoreError(f"Skill-local config scope does not match Source: {value}")
        _merge_skill_config(payload, fragment)
        sources.append(fragment_path)
    shared = payload.pop("shared_paths", {})
    if not isinstance(shared, dict):
        raise ConfigStoreError("shared_paths must be an object")
    for key, value in shared.items():
        if not re.fullmatch(r"[a-z][a-z0-9_]*", key) or not isinstance(value, str) or not value.startswith("<repo>/") or ".." in Path(value).parts:
            raise ConfigStoreError(f"invalid shared data path: {key}")

    def resolve(value: Any, trail: tuple[str, ...] = ()) -> Any:
        if isinstance(value, dict):
            return {key: resolve(item, (*trail, key)) for key, item in value.items()}
        if isinstance(value, list):
            return [resolve(item, trail) for item in value]
        if isinstance(value, str) and value.startswith("@shared:"):
            key = value[len("@shared:"):]
            if len(trail) < 4 or trail[0] != "skills" or "data" not in trail[2:] or key not in shared:
                raise ConfigStoreError(f"unknown or misplaced shared path: {'.'.join(trail)} -> {key}")
            return shared[key]
        return value

    return LoadedConfig(data=resolve(payload), sources=tuple(sources))


def skill_registration_path(name: str, path: Path | None = None) -> Path:
    """Locate the unique physical registration owner for lifecycle writes."""
    registry = Path(path or CONFIG_ROOT / "skills.yaml").absolute()
    root = registry.parent.parent
    loaded = load_skill_registry(registry)
    matches = [source for source in loaded.sources if name in _skill_document(source, root, {}).get("skills", {})]
    if len(matches) != 1:
        raise ConfigStoreError(f"Skill needs exactly one registration owner: {name}")
    return matches[0]


def load_section(name: str, section: str, *, include_local: bool = True) -> dict[str, Any]:
    payload = load_config(name, include_local=include_local).data
    value = payload.get(section)
    if not isinstance(value, dict):
        raise ConfigStoreError(f"{name}.yaml: section {section!r} must be an object")
    return copy.deepcopy(value)


def load_machine_config(name: str) -> LoadedConfig:
    """读取 app 私有的机器配置；该配置没有本机覆盖层。"""

    try:
        path = MACHINE_CONFIG_ROOTS[name]
    except KeyError as exc:
        raise ConfigStoreError(f"unknown machine config: {name}") from exc
    try:
        data = _load_yaml(path)
    except Exception as exc:  # noqa: BLE001 - 对外统一配置入口错误。
        raise ConfigStoreError(f"unable to load machine config {display_path(path)}: {exc}") from exc
    return LoadedConfig(data=data, sources=(path,))


def load_machine_section(name: str, section: str) -> dict[str, Any]:
    payload = load_machine_config(name).data
    value = payload.get(section)
    if not isinstance(value, dict):
        raise ConfigStoreError(f"{display_path(MACHINE_CONFIG_ROOTS[name])}: section {section!r} must be an object")
    return copy.deepcopy(value)
