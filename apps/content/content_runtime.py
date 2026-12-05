#!/usr/bin/env python3
"""content-runtime —— 内容草稿、媒体组装和发布包 CLI。

用法：
  .bin/agent_python content-runtime text draft --brief <需求> --platform xiaohongshu --allow-write
  .bin/agent_python content-runtime plan build --draft <draft.json> --out <plan.json> --allow-write
  .bin/agent_python content-runtime media probe <file>
  .bin/agent_python content-runtime media assemble --spec <plan.json> --out <dir> --allow-write
  .bin/agent_python content-runtime media render-card --spec <plan.json> --out <dir> --allow-write
  .bin/agent_python content-runtime review record --target <dir> --status pass --out <review.json> --allow-write
  .bin/agent_python content-runtime publish package --platform xiaohongshu --in <dir> --review <review.json> --allow-write

写门禁：text draft / plan build / assemble / render-card / review record / package 写入时必须带
--allow-write，否则仅 dry-run 或打印到 stdout。
重依赖按需延迟导入。
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path
from apps.content.shared.card_renderer import default_template_id, load_template, render_card
from apps.content.shared.image_quality import (
    ImageQualityError,
    assess_image,
    copy_or_render_image,
    image_format,
    load_quality_config,
    output_extension,
    render_image,
)
from apps.content.media_probe import detect_modality, probe_video
from apps.content.shared.platforms import (
    MEDIA_PLATFORMS,
    PLATFORM_SPEC,
    TEXT_PACKAGE_PLATFORMS,
    TEXT_PLATFORMS,
)
from apps.content.shared.artifact import (
    ContentArtifactError,
    artifact_payload,
    load_target_artifact,
    normalize_pending_items,
    scan_target_sensitive_urls,
    validate_artifact,
    version_matrix,
)
from apps.workspace.paths import WB_ROOT

from apps.workspace import fact_owner, project_scope, run_journal

# ─────────────────────────── 全局常量 ───────────────────────────

ROOT = WB_ROOT
CONTENT_MANAGER_ID = "content"
ACTIVE_PROJECT: project_scope.ProjectScope | None = None
IMAGE_EXT = {".jpg", ".jpeg", ".png", ".webp"}

PACKAGE_INTERMEDIATE_FILES = {"_meta.json", "plan.json", "render-manifest.json"}


def apply_project_scope(project_id: str, *, source: str = "active") -> project_scope.ProjectScope:
    global ACTIVE_PROJECT

    project = project_scope.set_active_project(project_id, source=source)
    ACTIVE_PROJECT = project
    return project


def resolve_content_path(value: str | Path) -> Path:
    path = Path(os.path.expandvars(str(value))).expanduser()
    if path.is_absolute():
        return path
    if ACTIVE_PROJECT is None:
        return ROOT / path
    parts = path.parts
    if parts and parts[0] in set(project_scope.project_ids()):
        return ROOT / path
    if parts and parts[0] == "runs":
        return ROOT / path
    if parts and parts[0] == "outputs":
        if len(parts) > 1 and parts[1] in set(project_scope.project_ids()):
            return ROOT / path
        return ACTIVE_PROJECT.outputs_root / Path(*parts[1:])
    if parts and parts[0] in {"documents", "knowledge", "kb", "media-inbox", "media-store"}:
        return ACTIVE_PROJECT.root / path
    return ROOT / path


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def display_path(path: Path) -> str:
    try:
        return str(path.relative_to(ROOT))
    except ValueError:
        return str(path)


def _active_project_id() -> str | None:
    return ACTIVE_PROJECT.id if ACTIVE_PROJECT is not None else project_scope.active_project_id()


def record_skill_write(skill: str, path: Path, *, action: str = "write", metadata: dict | None = None) -> None:
    run_journal.record_configured_write(
        skill=skill,
        target=path,
        project_id=_active_project_id(),
        action=action,
        metadata=metadata,
    )


def record_skill_tree(skill: str, root: Path, *, metadata: dict | None = None) -> None:
    journal = run_journal.begin_configured_run(
        skill=skill,
        manager=CONTENT_MANAGER_ID,
        project_id=_active_project_id(),
        trigger="content-runtime",
    )
    count = 0
    for path in sorted(root.rglob("*")):
        if path.is_file():
            journal.record_write(path, metadata=metadata)
            count += 1
    journal.finish("success", summary=f"recorded {count} file(s)")


def _read_json(path: Path):
    return json.loads(path.read_text(encoding="utf-8"))


def _write_json(path: Path, data) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")


def _target_digest(path: Path) -> dict[str, str | int]:
    target = path.resolve()
    if target.is_file():
        return {
            "kind": "file",
            "sha256": hashlib.sha256(target.read_bytes()).hexdigest(),
            "file_count": 1,
        }
    if not target.is_dir():
        raise ImageQualityError(f"审核目标不存在：{display_path(path)}")

    digest = hashlib.sha256()
    file_count = 0
    for item in sorted(target.rglob("*")):
        if not item.is_file():
            continue
        resolved = item.resolve()
        try:
            relative = resolved.relative_to(target)
        except ValueError as exc:
            raise ImageQualityError(f"审核目标包含目录外文件：{display_path(item)}") from exc
        digest.update(relative.as_posix().encode("utf-8"))
        digest.update(b"\0")
        digest.update(hashlib.sha256(resolved.read_bytes()).digest())
        digest.update(b"\0")
        file_count += 1
    return {
        "kind": "directory",
        "sha256": digest.hexdigest(),
        "file_count": file_count,
    }


def _require_skill_output(path: Path, skill: str) -> None:
    project_id = _active_project_id()
    if not project_id:
        return
    output_root = project_scope.resolve_skill_target(project_id, skill, "outputs").resolve()
    try:
        path.resolve().relative_to(output_root)
    except ValueError as exc:
        raise ImageQualityError(
            f"{skill} 输出必须位于 {display_path(output_root)}：{display_path(path)}"
        ) from exc


def _normalize_sources(data) -> list[dict]:
    if not data:
        return []
    if isinstance(data, dict):
        for key in ("sources", "items", "hits", "results"):
            if isinstance(data.get(key), list):
                return [x for x in data[key] if isinstance(x, dict)]
        return [data]
    if isinstance(data, list):
        return [x for x in data if isinstance(x, dict)]
    return []


def _load_sources(path: str | None) -> list[dict]:
    if not path:
        return []
    return _normalize_sources(_read_json(resolve_content_path(path)))


def _source_line(src: dict) -> str:
    title = (src.get("title") or Path(src.get("source_path") or "").stem or "素材").strip()
    caption = re.sub(r"\s+", " ", src.get("caption") or "").strip()
    return f"{title}：{caption[:80]}" if caption else title


def _derive_tags(brief: str, sources: list[dict]) -> list[str]:
    tags: list[str] = []
    seed = f"{brief} " + " ".join(str(s.get("title") or "") for s in sources)
    for word in ("数学思维", "亲子阅读", "图书推荐", "小学学习", "思维训练", "阅读启蒙"):
        if word in seed:
            tags.append(word)
    tags += ["图书推荐", "亲子阅读"]
    return list(dict.fromkeys(tags))[:5]


def _draft_title(brief: str, platform: str) -> str:
    topic = re.sub(r"[，。！？\s]+", "", brief)[:10] or "这本书"
    if platform in ("moments", "private_message", "wechat_group"):
        return topic
    return f"{topic}，适合和孩子一起读"[:20]


def _guess_modality_from_source(src: dict) -> str | None:
    if src.get("modality"):
        return src["modality"]
    sp = src.get("source_path")
    return detect_modality(resolve_content_path(sp)) if sp else None


# ─────────────────────────── 标识 / 哈希 ───────────────────────────

def file_hash(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


# ─────────────────────────── text / plan ───────────────────────────

def _draft_body(
    brief: str,
    platform: str,
    style: str,
    sources: list[dict],
    *,
    segment: str | None = None,
) -> str:
    facts = [_source_line(s) for s in sources[:3]]
    segment_context = {
        "preschool": "学前家庭更关注启蒙准备、亲子陪伴和孩子是否愿意参与",
        "primary": "小学家庭更关注当前学习场景、独立阅读和图书如何实际使用",
    }.get(segment)
    if platform == "private_message":
        lines = [f"您好，我最近整理了一份关于「{brief}」的阅读资料，想到可能适合您家孩子。"]
        if segment_context:
            lines.append(segment_context + "。")
        if facts:
            lines.append(f"我比较关注其中这一点：{facts[0]}")
        lines.append("如果您愿意，我可以再按孩子的年级和兴趣把适合先看的部分单独发您。")
        return "\n".join(lines)
    if platform == "wechat_group":
        lines = [
            f"家长们好，今天想和大家分享一份关于「{brief}」的阅读/学习素材。",
        ]
        if segment_context:
            lines.append(segment_context + "。")
        if facts:
            lines.append(f"里面有个点很适合和孩子聊：{facts[0]}")
        lines.append("这类内容不建议一次性讲太多，可以先陪孩子读一小段，再让孩子说说自己的理解。")
        lines.append("有需要的家长可以先收藏，后面也可以按孩子年级和兴趣再细看。")
        return "\n".join(lines)
    if platform == "moments":
        base = f"最近在看{brief}，里面有些内容挺适合和孩子一起聊。"
        if segment_context:
            base += f" {segment_context}。"
        if facts:
            base += f" 比如{facts[0]}。"
        base += "不急着给孩子灌输结论，更适合当成一次轻松的亲子阅读和讨论。"
        return base[:180]

    if platform == "official_account":
        lines = [
            f"想和大家系统聊聊「{brief}」。",
            "",
            "这类内容的价值，不只在于给出一个结论，更在于帮助孩子把阅读、观察和表达连接起来。",
        ]
        if segment_context:
            lines += ["", segment_context + "。"]
        if facts:
            lines += ["", "结合现有资料，可以先从以下几个角度展开："]
            lines.extend(f"{index}. {item}" for index, item in enumerate(facts, 1))
        lines += ["", f"整篇内容建议保持「{style}」：先讲清真实信息，再给可执行的阅读或使用建议。"]
        return "\n".join(lines)

    lines = [
        f"想给孩子找一份关于「{brief}」的阅读素材，可以先从这几本/这些内容看起。",
        "",
    ]
    if segment_context:
        lines += [segment_context + "。", ""]
    if facts:
        lines.append("我会优先看这几个点：")
        for i, item in enumerate(facts, 1):
            lines.append(f"{i}. {item}")
        lines.append("")
    lines += [
        f"整体更适合用「{style}」的方式讲：不硬推、不制造焦虑，先把书里有价值的知识点和孩子真实学习场景连起来。",
        "如果孩子最近正好在做相关主题，可以把它当作一次课外阅读和讨论素材。",
    ]
    return "\n".join(lines)


def cmd_text_draft(args) -> int:
    sources = _load_sources(args.sources)
    segment = getattr(args, "segment", None)
    single_reason = str(getattr(args, "single_version_reason", None) or "").strip() or None
    if segment and not single_reason:
        raise ImageQualityError("单版本草稿必须通过 --single-version-reason 记录适用性原因")
    if single_reason and not segment:
        raise ImageQualityError("--single-version-reason 必须与 --segment 一起使用")
    segments = [segment] if segment else ["preschool", "primary"]
    versions = {
        current: {
            "segment": current,
            "title": _draft_title(args.brief, args.platform),
            "body_text": _draft_body(
                args.brief,
                args.platform,
                args.style,
                sources,
                segment=current,
            ),
            "status": "ready",
        }
        for current in segments
    }
    first = versions[segments[0]]
    pending_items: list[dict[str, str]] = []
    if not sources:
        pending_items.append(
            {
                "summary": "缺少可回读来源，不能通过合规审核",
                "severity": "blocking",
                "status": "open",
            }
        )
    draft = artifact_payload(
        project_id=_active_project_id(),
        producer_skill="content-generate",
        kind="content-draft",
        data_status="drafted",
        review_status="pending",
        sources=sources,
        pending_items=pending_items,
        versions=version_matrix(segments, single_version_reason=single_reason),
        single_version_reason=single_reason,
        platform=args.platform,
        brief=args.brief,
        style=args.style,
        title=first["title"],
        body_text=first["body_text"],
        tags=_derive_tags(args.brief, sources) if args.platform == "xiaohongshu" else [],
        content_versions=versions,
        drafted_at=now_iso(),
    )
    if not args.out:
        print(json.dumps(draft, ensure_ascii=False, indent=2))
        return 0
    out = resolve_content_path(args.out)
    _require_skill_output(out, "content-generate")
    if not args.allow_write:
        print(f"[dry-run] 将写入文案草稿：{display_path(out)}（加 --allow-write 执行）")
        print(json.dumps({k: draft[k] for k in ("platform", "title", "tags")}, ensure_ascii=False, indent=2))
        return 0
    _write_json(out, draft)
    record_skill_write("content-generate", out, metadata={"command": "text draft", "platform": args.platform})
    print(f"[text] 文案草稿已写入：{display_path(out)}")
    return 0


def cmd_plan_build(args) -> int:
    draft = _read_json(resolve_content_path(args.draft))
    sources = _load_sources(args.sources) if args.sources else _normalize_sources(draft.get("sources"))
    platform = args.platform or draft.get("platform") or "xiaohongshu"
    if platform not in MEDIA_PLATFORMS:
        raise ImageQualityError(f"{platform} 是文本渠道，不能生成图片组装计划")
    out = resolve_content_path(args.out)
    _require_skill_output(out, "content-generate")
    plan = artifact_payload(
        project_id=_active_project_id(),
        producer_skill="content-generate",
        kind="content-plan",
        data_status="drafted",
        review_status="pending",
        sources=sources,
        pending_items=draft.get("pending_items"),
        versions=draft.get("version_matrix") or [],
        single_version_reason=draft.get("single_version_reason"),
        type=platform,
        template=default_template_id(platform),
        title=draft.get("title", out.stem),
        tags=draft.get("tags", []),
        body_text=draft.get("body_text", ""),
        content_versions=draft.get("versions") or {},
        images=[],
        clips=[],
        skipped_assets=[],
    )

    for src in sources:
        sp = src.get("source_path")
        if not sp:
            continue
        path = resolve_content_path(sp)
        modality = _guess_modality_from_source(src)
        if modality in ("image", "video") and not path.exists():
            plan["skipped_assets"].append({"source_path": sp, "reason": "not_exists"})
            continue
        if modality == "image":
            item = {"src": sp}
            for key in ("role", "mode", "format", "crop"):
                if src.get(key) is not None:
                    item[key] = src[key]
            if "role" not in item and src.get("asset_role"):
                item["role"] = src["asset_role"]
            if "cover" not in plan:
                plan["cover"] = item
            else:
                plan["images"].append(item)
        elif modality == "video":
            plan["clips"].append({"src": sp, "start": 0})

    if not args.allow_write:
        print(f"[dry-run] 将写入组装计划：{display_path(out)}（加 --allow-write 执行）")
        print(json.dumps(plan, ensure_ascii=False, indent=2))
        return 0
    _write_json(out, plan)
    record_skill_write("content-generate", out, metadata={"command": "plan build", "platform": platform})
    print(f"[plan] 组装计划已写入：{display_path(out)}")
    return 0


# ─────────────────────────── media ───────────────────────────

def cmd_probe(args) -> int:
    path = resolve_content_path(args.file)
    modality = detect_modality(path)
    info = {"file": str(path), "modality": modality, "exists": path.exists()}
    if modality == "video" and path.exists():
        try:
            d, w, h = probe_video(path)
            info.update(duration_s=d, width=w, height=h)
        except Exception as e:  # noqa: BLE001
            info["error"] = str(e)
    elif modality == "image" and path.exists():
        try:
            from PIL import Image
            with Image.open(path) as im:
                info.update(width=im.size[0], height=im.size[1], format=im.format)
        except Exception as e:  # noqa: BLE001
            info["error"] = str(e)
    print(json.dumps(info, ensure_ascii=False, indent=2))
    return 0


def _parse_image_size(value: str) -> tuple[int, int]:
    match = re.fullmatch(r"(\d+)[xX](\d+)", value.strip())
    if not match:
        raise argparse.ArgumentTypeError("尺寸格式必须为 WIDTHxHEIGHT，例如 1080x1440")
    size = int(match.group(1)), int(match.group(2))
    if min(size) <= 0:
        raise argparse.ArgumentTypeError("尺寸必须为正整数")
    return size


def cmd_quality_check(args) -> int:
    path = resolve_content_path(args.file)
    if not path.exists():
        print(f"FAIL: 图片不存在：{display_path(path)}", file=sys.stderr)
        return 2
    platform_spec = PLATFORM_SPEC.get(args.platform, PLATFORM_SPEC["xiaohongshu"])
    target = args.target or platform_spec[args.slot]
    report = assess_image(
        path,
        target,
        role=args.role,
        mode=args.mode,
        output_format=args.format,
    )
    report["file"] = display_path(path)
    report["platform"] = args.platform
    report["slot"] = args.slot
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 2 if report["status"] == "blocked" else 0


def _resize_image(src: Path, size: tuple[int, int], crop: list[int] | None, out: Path) -> None:
    """兼容旧调用；改为等比留白并应用统一质量门禁。"""

    output_format = "jpeg" if out.suffix.lower() in {".jpg", ".jpeg"} else "png"
    render_image(
        src,
        out,
        size,
        role="content",
        mode="pad",
        output_format=output_format,
        crop=crop,
    )


def _image_item(value) -> dict:
    return dict(value) if isinstance(value, dict) else {"src": value}


def _dedupe_manifest_records(records: list[dict]) -> list[dict]:
    result: list[dict] = []
    seen: set[tuple] = set()
    for record in records:
        if not isinstance(record, dict):
            continue
        key = (record.get("out"), record.get("from"), record.get("role"))
        if key in seen:
            continue
        seen.add(key)
        result.append(record)
    return result


def _prepare_image_job(
    value,
    *,
    slot: str,
    stem: str,
    target_size: tuple[int, int],
    config: dict,
) -> dict:
    item = _image_item(value)
    if not item.get("src"):
        raise ImageQualityError(f"{slot} 缺少 src")
    src_value = item["src"]
    src = resolve_content_path(src_value)
    if not src.exists():
        raise ImageQualityError(f"图片不存在：{display_path(src)}")
    role = item.get("role", "content")
    mode = item.get("mode")
    output_format = item.get("format")
    crop = item.get("crop")
    report = assess_image(
        src,
        target_size,
        role=role,
        mode=mode,
        output_format=output_format,
        crop=crop,
        config=config,
    )
    if report["status"] == "blocked":
        raise ImageQualityError(f"{Path(src_value).name}: {report['issues'][0]['message']}")
    return {
        "src": src,
        "src_value": src_value,
        "slot": slot,
        "stem": stem,
        "target_size": target_size,
        "role": report["role"],
        "mode": report["mode"],
        "format": report["format"],
        "crop": crop,
        "preflight": report,
    }


def cmd_assemble(args) -> int:
    plan = json.loads(resolve_content_path(args.spec).read_text(encoding="utf-8"))
    out_dir = resolve_content_path(args.out)
    _require_skill_output(out_dir, "content-generate")
    if not args.allow_write:
        print(f"[dry-run] 将组装到 {display_path(out_dir)}（加 --allow-write 执行）")
        print(f"  type={plan.get('type')} images={len(plan.get('images', []))} "
              f"clips={len(plan.get('clips', []))}")
        return 0

    ptype = plan.get("type", "xiaohongshu")
    spec_sz = PLATFORM_SPEC.get(ptype, PLATFORM_SPEC["xiaohongshu"])
    quality_config = load_quality_config()
    jobs: list[dict] = []

    if plan.get("cover"):
        jobs.append(_prepare_image_job(
            plan["cover"], slot="cover", stem="cover", target_size=spec_sz["cover"], config=quality_config,
        ))

    for i, img in enumerate(plan.get("images", [])):
        item = _image_item(img)
        size = tuple(item["resize"]) if item.get("resize") else spec_sz["image"]
        jobs.append(_prepare_image_job(
            item, slot="image", stem=f"img_{i:02d}", target_size=size, config=quality_config,
        ))

    out_dir.mkdir(parents=True, exist_ok=True)
    sources: list[tuple[str, str]] = []
    assets: list[dict] = []
    for job in jobs:
        out_name = f"{job['stem']}{output_extension(job['format'])}"
        report = render_image(
            job["src"],
            out_dir / out_name,
            job["target_size"],
            role=job["role"],
            mode=job["mode"],
            output_format=job["format"],
            crop=job["crop"],
            config=quality_config,
        )
        assets.append({
            "out": out_name,
            "from": Path(job["src_value"]).name,
            "slot": job["slot"],
            **report,
        })
        sources.append((out_name, job["src_value"]))

    clips_dir = out_dir / "clips"
    for i, clip in enumerate(plan.get("clips", [])):
        clips_dir.mkdir(exist_ok=True)
        _assemble_clip(clip, clips_dir / f"clip_{i:02d}.mp4")
        sources.append((f"clips/clip_{i:02d}.mp4", clip["src"]))

    source_rows = [{"out": o, "from": Path(s).name} for o, s in sources]
    manifest = artifact_payload(
        project_id=_active_project_id(),
        producer_skill="content-generate",
        kind="assembled-media",
        data_status="drafted",
        review_status="pending",
        sources=source_rows,
        pending_items=plan.get("pending_items"),
        versions=plan.get("version_matrix") or [],
        single_version_reason=plan.get("single_version_reason"),
        type=ptype,
        title=plan.get("title", out_dir.name),
        tags=plan.get("tags", []),
        body_text=plan.get("body_text", ""),
        content_versions=plan.get("content_versions") or {},
        generated_at=now_iso(),
        quality_policy={**quality_config["upscale"]},
        assets=assets,
    )
    meta = {
        key: manifest[key]
        for key in (
            "artifact_schema",
            "schema_version",
            "project_id",
            "producer_skill",
            "kind",
            "data_status",
            "review_status",
            "type",
            "title",
            "tags",
            "body_text",
            "content_versions",
            "sources",
            "pending_items",
            "version_matrix",
        )
    }
    _write_json(out_dir / "render-manifest.json", manifest)
    _write_json(out_dir / "_meta.json", meta)
    record_skill_tree("content-generate", out_dir, metadata={"command": "media assemble", "type": ptype})
    warnings = sum(asset["status"] == "warning" for asset in assets)
    print(f"[assemble] 已生成 {len(sources)} 个素材到 {display_path(out_dir)}（质量告警 {warnings}）")
    return 0


def cmd_render_card(args) -> int:
    spec_path = resolve_content_path(args.spec)
    spec = _read_json(spec_path)
    out_dir = resolve_content_path(args.out)
    _require_skill_output(out_dir, "content-generate")
    platform = spec.get("type", "xiaohongshu")
    template_id = args.template or spec.get("template") or default_template_id(platform)
    template = load_template(template_id)
    if not args.allow_write:
        print(f"[dry-run] 将用模板 {template_id} 生成图片卡到 {display_path(out_dir)}（加 --allow-write 执行）")
        print(json.dumps({
            "platform": platform,
            "template": template_id,
            "master": template["canvas"],
            "final": template["final"],
        }, ensure_ascii=False, indent=2))
        return 0

    result = render_card(
        spec,
        template_id=template_id,
        out_dir=out_dir,
        resolve_asset=resolve_content_path,
        name=args.name,
    )
    existing_path = out_dir / "render-manifest.json"
    existing = _read_json(existing_path) if existing_path.exists() else {}
    layers = result.pop("assets")
    final_file = result["final"]["file"]
    sources = [
        {"out": final_file, "from": layer["from"], "role": layer["role"]}
        for layer in layers
    ]
    result_fields = {
        key: value for key, value in result.items()
        if key not in {"schema_version", "kind", "generated_at"}
    }
    combined_sources = _dedupe_manifest_records([*existing.get("sources", []), *sources])
    manifest = artifact_payload(
        project_id=_active_project_id(),
        producer_skill="content-generate",
        kind="deterministic-card",
        data_status="drafted",
        review_status="pending",
        sources=combined_sources,
        pending_items=spec.get("pending_items") or existing.get("pending_items"),
        versions=spec.get("version_matrix") or existing.get("version_matrix") or [],
        single_version_reason=spec.get("single_version_reason") or existing.get("single_version_reason"),
        type=platform,
        title=spec.get("title", out_dir.name),
        tags=spec.get("tags", []),
        body_text=spec.get("body_text", ""),
        content_versions=spec.get("content_versions") or {},
        generated_at=now_iso(),
        layers=layers,
        assets=_dedupe_manifest_records([
            *[
                asset for asset in existing.get("assets", [])
                if isinstance(asset, dict) and asset.get("out") != final_file
            ],
            {
                "out": final_file,
                "role": "card",
                "status": "ok",
                "format": "png",
                "target_size": result["final"]["size"],
                "sha256": result["final"]["sha256"],
            },
        ]),
        **result_fields,
    )
    _write_json(existing_path, manifest)
    record_skill_tree(
        "content-generate",
        out_dir,
        metadata={"command": "media render-card", "type": platform, "template": template_id},
    )
    print(
        f"[render-card] {template_id} 已生成：{display_path(out_dir / final_file)} "
        f"（master {result['master']['size'][0]}x{result['master']['size'][1]}）"
    )
    return 0


def _assemble_clip(clip: dict, out_path: Path) -> None:
    cmd = ["ffmpeg", "-y", "-i", str(resolve_content_path(clip["src"])), "-ss", str(clip.get("start", 0))]
    if "end" in clip:
        cmd += ["-t", str(clip["end"] - clip.get("start", 0))]
    if clip.get("subtitle"):
        srt = out_path.with_suffix(".srt")
        srt.write_text(f"1\n00:00:00,000 --> 00:00:30,000\n{clip['subtitle']}\n", encoding="utf-8")
        cmd += ["-vf", f"subtitles={srt}"]
    cmd += ["-c:v", "libx264", "-crf", "23", str(out_path)]
    subprocess.run(cmd, check=True, capture_output=True)


# ─────────────────────────── publish helper ───────────────────────────

def _manifest_asset_images(meta: dict, source_dir: Path) -> list[Path]:
    manifest_entries = [item for item in meta.get("assets", []) if isinstance(item, dict)]
    seen: set[str] = set()
    images: list[Path] = []
    for item in manifest_entries:
        raw_out = item.get("out")
        if not raw_out or not isinstance(raw_out, str):
            continue
        rel = Path(raw_out)
        if rel.is_absolute() or rel.anchor:
            continue
        abs_path = (source_dir / rel).resolve(strict=False)
        try:
            abs_path.relative_to(source_dir.resolve(strict=False))
        except ValueError:
            continue
        if abs_path.suffix.lower() not in IMAGE_EXT or not abs_path.is_file():
            continue
        key = str(abs_path.relative_to(source_dir.resolve(strict=False)))
        if key in seen:
            continue
        seen.add(key)
        images.append(abs_path)
    return images


# ─────────────────────────── publish ───────────────────────────

def cmd_review_record(args) -> int:
    target = resolve_content_path(args.target).resolve()
    if not target.exists():
        raise ImageQualityError(f"审核目标不存在：{display_path(target)}")
    report = resolve_content_path(args.report).resolve() if args.report else None
    if report is not None and not report.is_file():
        raise ImageQualityError(f"审核报告不存在：{display_path(report)}")
    if args.status == "pass" and report is None:
        raise ImageQualityError("status=pass 必须提供可读审核报告 --report")
    out = resolve_content_path(args.out).resolve()
    _require_skill_output(out, "content-compliance-review")
    try:
        out.relative_to(target)
    except ValueError:
        pass
    else:
        raise ImageQualityError("审核凭证必须写在被审核草稿目录之外")

    artifact_path: Path | None = None
    target_artifact: dict = {}
    contract_error: str | None = None
    try:
        artifact_path, target_artifact = load_target_artifact(target)
        validate_artifact(target_artifact, require_ready=args.status == "pass")
    except ContentArtifactError as exc:
        contract_error = str(exc)
        if args.status == "pass":
            raise ImageQualityError(f"审核目标不能判定 pass：{exc}") from exc
    credential_urls = scan_target_sensitive_urls(target)
    if args.status == "pass" and credential_urls:
        raise ImageQualityError("审核目标包含带凭证参数的外链，不能判定 pass")
    checks = {
        "report_present": report is not None,
        "artifact_contract": contract_error is None,
        "sources_present": bool(target_artifact.get("sources")),
        "blocking_pending_clear": not any(
            item.get("severity") == "blocking" and item.get("status") == "open"
            for item in normalize_pending_items(target_artifact.get("pending_items"))
        ) if target_artifact else False,
        "version_matrix_valid": contract_error is None,
        "credential_urls_clear": not credential_urls,
    }
    pending_items = [] if args.status == "pass" else [
        {
            "summary": f"审核结论为 {args.status}，需回到内容 owner 处理",
            "severity": "blocking",
            "status": "open",
        }
    ]
    payload = artifact_payload(
        project_id=_active_project_id(),
        producer_skill="content-compliance-review",
        kind="content-review",
        data_status="checked",
        review_status=args.status,
        sources=target_artifact.get("sources") or [],
        pending_items=pending_items,
        versions=target_artifact.get("version_matrix") or [],
        single_version_reason=target_artifact.get("single_version_reason"),
        status=args.status,
        target={"path": display_path(target), **_target_digest(target)},
        target_artifact=display_path(artifact_path) if artifact_path is not None else None,
        report=display_path(report) if report is not None else None,
        checks=checks,
        contract_error=contract_error,
        reviewed_at=now_iso(),
    )
    if not args.allow_write:
        print(f"[dry-run] 将写入审核凭证：{display_path(out)}（加 --allow-write 执行）")
        print(json.dumps(payload, ensure_ascii=False, indent=2))
        return 0

    _write_json(out, payload)
    record_skill_write(
        "content-compliance-review",
        out,
        metadata={"command": "review record", "status": args.status},
    )
    print(f"[review] 审核凭证已写入：{display_path(out)}（{args.status}）")
    return 0


def _load_pass_review(review_path: Path, in_dir: Path) -> dict:
    if not review_path.is_file():
        raise ImageQualityError(f"审核凭证不存在：{display_path(review_path)}")
    try:
        review_path.resolve().relative_to(in_dir.resolve())
    except ValueError:
        pass
    else:
        raise ImageQualityError("审核凭证必须位于被审核草稿目录之外")

    review = _read_json(review_path)
    try:
        validate_artifact(
            review,
            expected_skill="content-compliance-review",
            require_ready=False,
        )
    except ContentArtifactError as exc:
        raise ImageQualityError(f"审核凭证不满足共享契约：{exc}") from exc
    if review.get("kind") != "content-review" or review.get("data_status") != "checked":
        raise ImageQualityError("审核凭证类型或 data_status 无效")
    if review.get("status") != "pass":
        raise ImageQualityError(f"审核状态为 {review.get('status') or 'unknown'}，不能生成发布包")
    try:
        validate_artifact(
            review,
            expected_skill="content-compliance-review",
            require_ready=True,
        )
    except ContentArtifactError as exc:
        raise ImageQualityError(f"审核凭证尚未通过发布门禁：{exc}") from exc
    project_id = _active_project_id()
    if project_id and review.get("project_id") != project_id:
        raise ImageQualityError("审核凭证 project_id 与当前项目不一致")
    checks = review.get("checks")
    required_checks = {
        "report_present",
        "artifact_contract",
        "sources_present",
        "blocking_pending_clear",
        "version_matrix_valid",
        "credential_urls_clear",
    }
    if not isinstance(checks, dict) or any(checks.get(name) is not True for name in required_checks):
        raise ImageQualityError("审核凭证缺少全部通过的确定性 checks")
    report_value = review.get("report")
    if not isinstance(report_value, str) or not resolve_content_path(report_value).is_file():
        raise ImageQualityError("审核凭证关联的人读报告不存在")

    target = review.get("target")
    if not isinstance(target, dict) or not isinstance(target.get("path"), str):
        raise ImageQualityError("审核凭证缺少 target.path")
    reviewed_target = resolve_content_path(target["path"]).resolve()
    if reviewed_target != in_dir.resolve():
        raise ImageQualityError("审核凭证目标与待打包目录不一致")
    current = _target_digest(in_dir)
    if target.get("sha256") != current["sha256"] or target.get("file_count") != current["file_count"]:
        raise ImageQualityError("草稿在审核后发生变化，需要重新审核")
    return {
        "path": display_path(review_path),
        "status": "pass",
        "reviewed_at": review.get("reviewed_at"),
        "target_sha256": current["sha256"],
        "version_matrix": review.get("version_matrix") or [],
        "single_version_reason": review.get("single_version_reason"),
    }


def _package_output_dir(args, in_dir: Path, platform: str) -> Path:
    if args.out:
        return resolve_content_path(args.out)
    if ACTIVE_PROJECT is not None:
        drafted_root = project_scope.resolve_skill_target(
            ACTIVE_PROJECT.id, "content-generate", "outputs"
        ).resolve()
        checked_root = project_scope.resolve_skill_target(
            ACTIVE_PROJECT.id, "content-package", "outputs"
        ).resolve()
        try:
            relative = in_dir.resolve().relative_to(drafted_root)
        except ValueError:
            pass
        else:
            return checked_root / relative / platform
    return in_dir / platform


def cmd_package(args) -> int:
    in_dir = resolve_content_path(args.in_dir).resolve()
    platform = args.platform
    review_path = resolve_content_path(args.review).resolve()
    review_evidence = _load_pass_review(review_path, in_dir)
    manifest_path = in_dir / "render-manifest.json"
    meta_path = next(
        (path for path in (manifest_path, in_dir / "_meta.json", in_dir / "draft.json") if path.exists()),
        in_dir / "_meta.json",
    )
    meta = json.loads(meta_path.read_text(encoding="utf-8")) if meta_path.exists() else {}

    package_manifest = artifact_payload(
        project_id=_active_project_id(),
        producer_skill="content-package",
        kind="content-package",
        data_status="checked",
        review_status="pass",
        sources=list(meta.get("sources") or []),
        pending_items=list(meta.get("pending_items") or []),
        versions=meta.get("version_matrix") or review_evidence.get("version_matrix") or [],
        single_version_reason=meta.get("single_version_reason") or review_evidence.get("single_version_reason"),
        platform=platform,
        generated_at=now_iso(),
        content_versions=meta.get("content_versions") or {},
        source={"path": display_path(in_dir.resolve()), "sha256": review_evidence["target_sha256"]},
        review=review_evidence,
        assets=[],
    )
    try:
        validate_artifact(package_manifest, expected_skill="content-package", require_ready=True)
    except ContentArtifactError as exc:
        raise ImageQualityError(f"发布包前置门禁失败：{exc}") from exc

    out_dir = _package_output_dir(args, in_dir, platform).resolve()
    _require_skill_output(out_dir, "content-package")
    source_dir = in_dir
    deterministic_image: Path | None = None
    if meta.get("kind") == "deterministic-card":
        rendered_platform = meta.get("platform") or meta.get("type")
        if rendered_platform != platform:
            raise ImageQualityError(
                f"图片卡平台为 {rendered_platform or 'unknown'}，不能按 {platform} 打包"
            )
        rendered_final = meta.get("final", {}).get("file")
        if not rendered_final:
            raise ImageQualityError("确定性图片卡 manifest 缺少 final.file")
        rendered_final_path = (in_dir / rendered_final).resolve()
        try:
            rendered_final_path.relative_to(in_dir.resolve())
        except ValueError as exc:
            raise ImageQualityError("确定性图片卡 final.file 超出输入目录") from exc
        if not rendered_final_path.exists():
            raise ImageQualityError(f"确定性图片卡成品不存在：{rendered_final}")
        if rendered_final_path.parent != (in_dir / platform).resolve():
            raise ImageQualityError(f"确定性图片卡成品目录与平台不一致：{rendered_final}")
        source_dir = rendered_final_path.parent
        deterministic_image = rendered_final_path
        source_dir_relative = source_dir.resolve(strict=False)
        allowed_from_manifest = {
            str(path.relative_to(source_dir_relative).as_posix()) for path in _manifest_asset_images(meta, source_dir)
            if path.suffix.lower() in IMAGE_EXT
        } or {str(rendered_final_path.relative_to(source_dir_relative).as_posix())}
        extra_images = sorted(
            str(path.name) for path in source_dir.iterdir()
            if path.is_file()
            and path.suffix.lower() in IMAGE_EXT
            and path.resolve() != deterministic_image
            and str(path.relative_to(source_dir_relative).as_posix()) not in allowed_from_manifest
        )
        if extra_images:
            raise ImageQualityError(f"平台目录含 manifest 未声明图片：{', '.join(extra_images)}")
    if not args.allow_write:
        print(f"[dry-run] 将打包 {platform} 成品包到 {display_path(out_dir)}/（加 --allow-write 执行）")
        return 0

    out_dir.mkdir(parents=True, exist_ok=True)
    order: list[str] = []
    transfers: list[dict] = []
    if platform in TEXT_PACKAGE_PLATFORMS:
        for path in sorted(in_dir.rglob("*")):
            if not path.is_file() or path.name in PACKAGE_INTERMEDIATE_FILES:
                continue
            relative = path.relative_to(in_dir)
            destination = out_dir / relative
            destination.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(path, destination)
            rendered = relative.as_posix()
            transfers.append({"file": rendered, "operation": "copied", "sha256": file_hash(destination)})
            order.append(rendered)
    else:
        spec_sz = PLATFORM_SPEC[platform]
        if deterministic_image is None:
            manifest_images = _manifest_asset_images(meta, source_dir)
            if manifest_images:
                imgs = manifest_images
            else:
                imgs = sorted(
                    path for path in source_dir.iterdir() if path.is_file() and path.suffix.lower() in IMAGE_EXT
                )
        else:
            imgs = [deterministic_image]
        clips = sorted((in_dir / "clips").glob("*.mp4"))
        roles = {
            str(Path(asset.get("out")).as_posix()): asset.get("role", "content")
            for asset in meta.get("assets", [])
            if isinstance(asset, dict) and asset.get("out")
        }
        for path in imgs[: spec_sz["max_images"]]:
            size = spec_sz["cover"] if path.stem == "cover" else spec_sz["image"]
            source_format = image_format(path)
            output_format = source_format if source_format in {"jpeg", "png"} else "png"
            out_name = f"{path.stem}{output_extension(output_format)}"
            relative_out = str(path.relative_to(source_dir.resolve(strict=False)).as_posix())
            report = copy_or_render_image(
                path,
                out_dir / out_name,
                size,
                role=roles.get(relative_out, roles.get(path.name, "content")),
                output_format=output_format,
            )
            transfers.append({"file": out_name, "operation": report["operation"], "sha256": report["sha256"]})
            order.append(out_name)
        if clips:
            clips_out = out_dir / "clips"
            clips_out.mkdir(exist_ok=True)
            for path in clips:
                shutil.copy2(path, clips_out / path.name)
                order.append(f"clips/{path.name}")
    package_manifest["assets"] = transfers
    _write_json(out_dir / "package-manifest.json", package_manifest)
    (out_dir / "publish-checklist.md").write_text(
        _build_checklist(platform, meta, order, review_evidence),
        encoding="utf-8",
    )
    record_skill_tree("content-package", out_dir, metadata={"command": "publish package", "platform": platform})
    print(f"[package] {platform} 成品包就绪：{display_path(out_dir)}（{len(order)} 个素材 + publish-checklist.md）")
    return 0


def _build_checklist(platform: str, meta: dict, order: list[str], review: dict) -> str:
    title = meta.get("title", "")
    body = meta.get("body_text", "")
    tags = meta.get("tags", [])
    sources = meta.get("sources", [])
    pname = {
        "xiaohongshu": "小红书",
        "moments": "朋友圈",
        "private_message": "企微私信",
        "wechat_group": "企微社群",
        "official_account": "公众号",
    }.get(platform, platform)
    lines = [f"# 发布清单 - {title}", "", f"## 平台\n{pname}", ""]
    content_versions = meta.get("content_versions") or {}
    if content_versions:
        segment_names = {"preschool": "学前版", "primary": "小学版"}
        for segment, value in content_versions.items():
            if not isinstance(value, dict):
                continue
            lines += [
                f"## {segment_names.get(segment, segment)}",
                "",
                f"### 标题\n{value.get('title') or title}",
                "",
                f"### 正文\n{value.get('body_text') or body}",
                "",
            ]
    else:
        if platform == "xiaohongshu":
            lines += [f"## 标题\n{title}", ""]
        lines += [f"## 正文\n{body}", ""]
    lines += ["## 素材顺序"]
    for i, name in enumerate(order, 1):
        lines.append(f"{i}. {name}")
    lines.append("")
    if platform == "xiaohongshu" and tags:
        lines += ["## 话题标签", " ".join(f"#{t}" for t in tags), ""]
    lines += ["## 素材来源（仅文件名，不含绝对路径）"]
    for s in sources:
        lines.append(f"- {s.get('out')} ← {s.get('from')}")
    lines += [
        "",
        "## 审核",
        f"- 状态：{review['status']}",
        f"- 凭证：{review['path']}",
        "",
        "## 状态",
        "已审核，待人工发布",
        "",
    ]
    return "\n".join(lines)


# ─────────────────────────── CLI ───────────────────────────

def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="content-runtime", description="内容草稿、媒体组装、审核凭证与发布包 CLI")
    p.add_argument("--project", help="项目 scope；省略时按 content 默认项目、cwd、producer/WB_PROJECT、root .env 解析")
    sub = p.add_subparsers(dest="domain", required=True)

    text = sub.add_parser("text", help="文案草稿").add_subparsers(dest="action", required=True)
    draft = text.add_parser("draft")
    draft.add_argument("--brief", required=True)
    draft.add_argument("--platform", required=True, choices=TEXT_PLATFORMS)
    draft.add_argument("--style", default="知识科普")
    draft.add_argument("--sources", help="kb search --json 的结果文件")
    draft.add_argument("--segment", choices=("preschool", "primary"), help="显式单版本；缺省生成学前和小学两版")
    draft.add_argument("--single-version-reason", help="单版本适用性原因；必须与 --segment 同时使用")
    draft.add_argument("--out", help="输出 draft.json；缺省时打印到 stdout")
    draft.add_argument("--allow-write", action="store_true")
    draft.set_defaults(func=cmd_text_draft)

    plan = sub.add_parser("plan", help="组装计划").add_subparsers(dest="action", required=True)
    build = plan.add_parser("build")
    build.add_argument("--draft", required=True)
    build.add_argument("--sources", help="覆盖 draft 中 sources 的素材 JSON")
    build.add_argument("--platform", choices=MEDIA_PLATFORMS)
    build.add_argument("--out", required=True)
    build.add_argument("--allow-write", action="store_true")
    build.set_defaults(func=cmd_plan_build)

    media = sub.add_parser("media", help="媒体").add_subparsers(dest="action", required=True)
    pr = media.add_parser("probe")
    pr.add_argument("file")
    pr.set_defaults(func=cmd_probe)
    quality = media.add_parser("quality-check", help="检查图片尺寸、放大比例与输出策略")
    quality.add_argument("file")
    quality.add_argument("--platform", default="xiaohongshu", choices=MEDIA_PLATFORMS)
    quality.add_argument("--slot", default="image", choices=["cover", "image"])
    quality.add_argument("--target", type=_parse_image_size, help="覆盖平台尺寸，格式 WIDTHxHEIGHT")
    quality.add_argument("--role", default="content")
    quality.add_argument("--mode", choices=["fit", "pad"])
    quality.add_argument("--format", choices=["jpeg", "png"])
    quality.set_defaults(func=cmd_quality_check)
    asm = media.add_parser("assemble")
    asm.add_argument("--spec", required=True)
    asm.add_argument("--out", required=True)
    asm.add_argument("--allow-write", action="store_true")
    asm.set_defaults(func=cmd_assemble)
    card = media.add_parser("render-card", help="按确定性 2x 模板生成图片卡")
    card.add_argument("--spec", required=True)
    card.add_argument("--template", help="模板 id；缺省时读取 plan.json 或按平台选择")
    card.add_argument("--out", required=True)
    card.add_argument("--name", default="card_01")
    card.add_argument("--allow-write", action="store_true")
    card.set_defaults(func=cmd_render_card)

    pub = sub.add_parser("publish", help="发布打包").add_subparsers(dest="action", required=True)
    pk = pub.add_parser("package")
    pk.add_argument("--platform", required=True, choices=TEXT_PLATFORMS)
    pk.add_argument("--in", dest="in_dir", required=True)
    pk.add_argument("--review", required=True, help="status=pass 的结构化审核凭证")
    pk.add_argument("--out", help="成品包目录")
    pk.add_argument("--allow-write", action="store_true")
    pk.set_defaults(func=cmd_package)

    review = sub.add_parser("review", help="审核凭证").add_subparsers(dest="action", required=True)
    review_record = review.add_parser("record")
    review_record.add_argument("--target", required=True, help="被审核的草稿文件或目录")
    review_record.add_argument("--status", required=True, choices=["pass", "revise", "blocked"])
    review_record.add_argument("--report", help="对应的人读审核报告")
    review_record.add_argument("--out", required=True, help="结构化 review.json 输出路径")
    review_record.add_argument("--allow-write", action="store_true")
    review_record.set_defaults(func=cmd_review_record)


    return p


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        # 只打印草稿时可以没有项目；实际写入必须先取得项目，随后按 Skill 校验输出目标。
        stdout_draft = args.func is cmd_text_draft and not args.out
        resolution = fact_owner.resolve_manager_project_detail(
            CONTENT_MANAGER_ID, args.project,
            require=getattr(args, "allow_write", False) and not stdout_draft,
        )
        resolved = resolution.project_id
    except (fact_owner.FactOwnerError, project_scope.ProjectScopeError) as exc:
        print(f"FAIL: {exc}", file=sys.stderr)
        return 2
    if resolved:
        apply_project_scope(resolved, source=resolution.source or "active")
        args.project = resolved
    try:
        return args.func(args)
    except (ImageQualityError, ContentArtifactError, project_scope.ProjectScopeError) as exc:
        print(f"FAIL: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
