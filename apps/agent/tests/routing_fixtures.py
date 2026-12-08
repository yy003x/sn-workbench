import json
from importlib import import_module
from pathlib import Path
import shutil

import yaml

from apps.agent import skill_control_plane
from apps.workspace.paths import WB_ROOT


def published_routing(directory: Path, published: set[str] | None = None, *, roots: list[str] | None = None) -> tuple[Path, Path]:
    """用真实 Source 在临时目录生成指定发布范围的路由与 catalog。"""
    plane = skill_control_plane.load_control_plane()
    plane["control_plane"]["projections"]["retired_skills"] = sorted(set(plane["skills"]) - published) if published is not None else []
    source = directory / "configs/skills.yaml"
    source.parent.mkdir(parents=True)
    (source.parent / "projects").symlink_to(WB_ROOT / "configs/projects")
    source.write_text(json.dumps(plane), encoding="utf-8")
    routing = directory / "routing.json"
    routing.write_text(json.dumps(skill_control_plane.routing_compatibility_view(source)), encoding="utf-8")
    catalog = directory / "catalog.json"
    refresh = import_module("skills.internal.sn-chat.scripts.refresh")
    for scope in ("public", "internal"):
        for skill_file in (WB_ROOT / "skills" / scope).glob("*/SKILL.md"):
            target = directory / skill_file.parent.relative_to(WB_ROOT)
            target.mkdir(parents=True)
            shutil.copyfile(skill_file, target / "SKILL.md")
            metadata = skill_file.with_name("routing.yaml")
            if metadata.is_file():
                shutil.copyfile(metadata, target / metadata.name)
    config_path = directory / "skills/internal/sn-chat/config.yaml"
    setup = yaml.safe_load(refresh.DEFAULT_CONFIG.read_text(encoding="utf-8"))
    if roots is not None:
        setup["skill_registry"]["roots"] = roots
    config_path.write_text(json.dumps(setup, ensure_ascii=False), encoding="utf-8")
    refresh.refresh(
        check=False,
        config_path=config_path,
        catalog_path=catalog,
        manifest_path=directory / "manifest.json",
    )
    return routing, catalog
