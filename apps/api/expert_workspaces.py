from __future__ import annotations

import io
import hashlib
import json
import re
import zipfile
from functools import lru_cache
from pathlib import Path

import yaml
from jsonschema import Draft202012Validator
from referencing import Registry, Resource
from dotenv import dotenv_values

from apps.api.expert_files import private_file, workspace_ref
from apps.api.expert_store import ExpertError, digest, find, now, put, text


@lru_cache
def validators():
    folder = Path(__file__).parent / "conf" / "expert"
    schemas = {name: json.loads((folder / (name + ".schema.json")).read_text()) for name in ("expert", "workflow", "request", "result")}
    registry = Registry().with_resources((schema["$id"], Resource.from_contents(schema)) for schema in schemas.values())
    return {name: Draft202012Validator(schema, registry=registry) for name, schema in schemas.items()}


def validate(kind, value):
    issue = next(validators()[kind].iter_errors(value), None)
    if issue:
        raise ExpertError(f"{kind} 契约校验失败（{issue.json_path} / {issue.validator}）")
    return value


def resource(root, ref):
    if any(p.casefold() == "tasks" for p in workspace_ref(ref).parts):
        raise ExpertError("Task 数据不能作为 Workspace 资源", 403)
    return private_file(root, ref, 2 * 1024 * 1024).decode()


def context_files(root, entries):
    paths = []
    for ref in entries:
        if ref.startswith("@"):
            name = ref[1:]
            if not name.endswith(".json"):
                raise ExpertError("上下文分组须为 JSON 清单")
            group = json.loads(resource(root, name))
            if (not isinstance(group, dict) or set(group) != {"files"} or not isinstance(group["files"], list)
                    or not group["files"] or any(not isinstance(p, str) or p.startswith("@") for p in group["files"])):
                raise ExpertError("上下文分组须列出实际文件")
            paths.extend([name, *group["files"]])
        else:
            paths.append(ref)
        if len(paths) > 512:
            raise ExpertError("上下文文件数超限")
    return paths


def extension_files(path):
    if path.is_file():
        files = [path]
    elif path.is_dir():
        files = [f for f in path.rglob("*") if f.is_file() and not any(p.startswith(".") or p == "node_modules"
                 for p in f.relative_to(path).parts) and f.suffix in (".ts", ".js", ".mjs", ".cjs", ".json")]
    else:
        raise ExpertError("声明的 Pi 扩展不存在")
    if not files or len(files) > 1024:
        raise ExpertError("声明的 Pi 扩展缺少入口或过大")
    return {str(f): hashlib.sha256(private_file(f.parent if path.is_file() else path,
            f.name if path.is_file() else f.relative_to(path).as_posix(), 4 * 1024 * 1024)).hexdigest() for f in files}


def frontmatter(body):
    if not body.startswith("---\n"):
        return {}, body
    header, divider, rest = body[4:].partition("\n---\n")
    meta = yaml.safe_load(header)
    if not divider or not isinstance(meta, dict):
        raise ExpertError("Markdown 元数据无效")
    return meta, rest.strip()


def mapped(value, source):
    def lookup(match):
        selected = source
        for key in match.group(1).split("."):
            if key in ("__proto__", "constructor", "prototype") or not isinstance(selected, dict) or key not in selected:
                raise ExpertError("业务输入映射无法解析：" + match.group(1))
            selected = selected[key]
        return selected
    if isinstance(value, list):
        return [mapped(v, source) for v in value]
    if isinstance(value, dict):
        return {k: mapped(v, source) for k, v in value.items()}
    if isinstance(value, str):
        pattern = r"\$\{([^{}]+)\}"
        exact = re.fullmatch(pattern, value)
        if exact:
            return lookup(exact)
        def replace(match):
            found = lookup(match)
            if not isinstance(found, (str, float, int)):
                raise ExpertError("业务路径只支持标量插值")
            return str(found).lower() if isinstance(found, bool) else str(found)
        return re.sub(pattern, replace, value)
    return value


def workflow(root, raw):
    result = validate("workflow", raw)
    if result.get("io"):
        io_doc = json.loads(resource(root, result["io"]))["workflowIO"]
        roots, defaults, overrides = (io_doc.get(k, {}) for k in ("roots", "defaults", "steps"))
        ids = {s["id"] for stage in result["stages"] for s in stage["steps"]}
        if set(overrides) - ids:
            raise ExpertError("workflowIO 引用了未知步骤")
        for stage in result["stages"]:
            for step in stage["steps"]:
                if any(k in step for k in ("parameters", "input", "files", "completion")):
                    raise ExpertError("使用 workflowIO 的 Step 不可重复声明输入输出")
                for k in ("files", "parameters", "completion"):
                    merged = {**defaults.get(k, {}), **overrides.get(step["id"], {}).get(k, {})}
                    if merged:
                        # 此处只展开 ioRoots；实际业务表达式在创建 Attempt 时求值。
                        def expand(obj):
                            if isinstance(obj, dict):
                                return {a: expand(b) for a, b in obj.items()}
                            if isinstance(obj, list):
                                return [expand(v) for v in obj]
                            if isinstance(obj, str):
                                return re.sub(r"\$\{ioRoots\.([^{}]+)\}", lambda m: roots[m.group(1)], obj)
                            return obj
                        step[k] = expand(merged)
        validate("workflow", result)
    return result


def definition(root, expert, flow, overrides=None):
    validate("expert", expert)
    validate("workflow", flow)
    name = text(expert["name"], "Workspace 名称", 64)
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}", name):
        name = root.name
    assets, stages, seen_stages, seen_steps = {}, [], set(), {}
    ctx = expert.get("context", {})
    identity = resource(root, ctx.get("identity", "expert.md"))
    rules = [resource(root, r) for r in ctx.get("rules", [])]
    if ctx.get("memory"):
        memory_path = root / ctx["memory"]
        if memory_path.is_dir():
            names = sorted(p.relative_to(root).as_posix() for p in memory_path.glob("*.md"))
        else:
            names = [ctx["memory"]]
        left = expert.get("execution", {}).get("memory_max_chars", 12000)
        for path in names:
            if not left:
                break
            body = resource(root, path)[:left]
            rules.append(body)
            left -= len(body)
    for stage in flow["stages"]:
        if stage["id"] in seen_stages:
            raise ExpertError("Stage ID 重复")
        seen_stages.add(stage["id"])
        meta, role = frontmatter(resource(root, stage["agent"])) if stage.get("agent") else ({}, "")
        settings = {k: v for k, v in meta.items() if k in ("model", "provider", "thinking", "runner", "extensions", "requiresImages", "session")}
        settings.update(overrides or {})
        settings["workspaceTools"] = True
        runner = settings.get("runner", "pi")
        if (runner not in ("pi", "codex", "claude") or settings.get("session", "fresh") != "fresh"
                or "modelTier" in meta or "contextWindow" in meta or settings.get("model") == "inherit"):
            raise ExpertError("Agent 使用了不兼容的 runner 或会话设置")
        if any(not isinstance(settings[k], str) or not settings[k].strip() or settings[k] == "inherit"
               for k in ("model", "provider", "thinking") if k in settings) or type(settings.get("requiresImages", False)) is not bool:
            raise ExpertError("Agent 模型、提供方或图片能力设置无效")
        extensions = settings.get("extensions", [])
        if (not isinstance(extensions, list) or any(not isinstance(e, str) or not e.strip() for e in extensions)
                or len(set(extensions)) != len(extensions) or extensions and runner != "pi"):
            raise ExpertError("Pi 扩展必须是 Pi Stage 上显式登记的唯一文件或目录")
        if settings.get("requiresImages") and runner == "claude":
            raise ExpertError("Claude SDK 无法核实所选模型的图片能力")
        if extensions:
            settings["extensions"] = [str((root / e).resolve(strict=True)) for e in extensions]
            settings["extensionFiles"] = {k: v for e in settings["extensions"] for k, v in extension_files(Path(e)).items()}
        steps = []
        for step in stage["steps"]:
            if step["id"] in seen_steps:
                raise ExpertError("Step ID 重复")
            source = (step.get("batch") or {}).get("from")
            if source and seen_steps.get(source["step_id"]) != source["stage_id"]:
                raise ExpertError("Batch 来源须是已定义的前序 Step")
            seen_steps[step["id"]] = stage["id"]
            asset = step["skill"]
            assets[asset] = resource(root, asset)
            context = context_files(root, step.get("context", []))
            for path in context:
                assets[path] = resource(root, path)
            steps.append({**step, "context": context, "instruction": "执行已登记的业务 Skill：" + asset, "output": "按本步业务完成契约交付"})
        stages.append({"id": stage["id"], "runner": runner, "settings": settings, "role": role, "steps": steps})
    scripts = {}
    for skill in {s["skill"] for stage in stages for s in stage["steps"]}:
        folder = (root / skill).parent
        if folder == root:
            continue
        for path in folder.rglob("*"):
            if path.is_file() and path.suffix in (".py", ".sh", ".js", ".mjs", ".cjs") and not any(
                    p.startswith(".") or p == "node_modules" for p in path.relative_to(folder).parts):
                ref = path.relative_to(root).as_posix()
                scripts[ref] = digest(resource(root, ref))
    resources = {"expert.yaml", "workflow.yaml", ctx.get("identity", "expert.md"), *ctx.get("rules", []), *assets, *scripts}
    resources.update(v for v in (flow.get("io"), ctx.get("memory"), *(s.get("agent") for s in flow["stages"])) if v)
    resources.update(a["workflow"] for a in expert.get("actions", {}).values())
    return {"kind": "workspace", "id": name, "sourceRoot": str(root), "expert": expert, "identity": identity,
            "resourceRefs": sorted(resources), "businessScripts": scripts,
            "rules": rules, "skills": assets, "workflow": flow, "design": {"title": expert.get("description") or name, "stages": stages}}


def skill_scripts(release, skill):
    folder = Path(skill).parent
    if folder == Path("."):
        return {}
    folders = {Path(s["skill"]).parent for stage in release["design"]["stages"] for s in stage["steps"]}
    result = {}
    for name, checksum in release.get("businessScripts", {}).items():
        # 嵌套 Skill 的脚本归最近的 Skill 目录。
        owner = next((p for p in Path(name).parents if p in folders), None)
        if owner == folder:
            result[name] = checksum
    return result


def register(db, root, name=None):
    root = Path(root).expanduser().resolve(strict=True)
    expert = validate("expert", yaml.safe_load(resource(root, "expert.yaml")))
    raw = yaml.safe_load(resource(root, "workflow.yaml"))
    overrides = {}
    try:
        content = private_file(root, ".env", 65536).decode()
    except FileNotFoundError:
        pass
    else:
        values = dotenv_values(stream=io.StringIO(content), interpolate=False)
        overrides = {k: values["pi_expert_" + k] for k in ("runner", "provider", "model", "thinking") if values.get("pi_expert_" + k)}
    release = definition(root, expert, workflow(root, raw), overrides)
    release["id"] = name or release["id"]
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}", release["id"]):
        raise ExpertError("请用 --name 为此 Workspace 指定接口名称")
    release["overrides"] = overrides
    release["actions"] = {name: definition(root, expert, workflow(root, yaml.safe_load(resource(root, a["workflow"]))), overrides)
                          for name, a in expert.get("actions", {}).items()}
    # 管理端显式登记的脚本只按原声明启动；运行前再次核对字节。
    scripts = [d["script"] for d in expert.get("invocations", {}).values()]
    if expert.get("notifications"):
        scripts.append(expert["notifications"]["script"])
    resolver = expert.get("commands", {}).get("start", {}).get("task_id_resolver")
    if resolver:
        scripts.append(resolver)
    release["scriptHashes"] = {path: digest(resource(root, path)) for path in scripts}
    protected = sorted({*release["resourceRefs"], *scripts, *(r for a in release["actions"].values() for r in a["resourceRefs"])})
    for item in [release, *release["actions"].values()]:
        item["resourceRefs"] = protected
    current = find(db, "release", release["id"])
    if current and current.get("sourceRoot") != str(root):
        raise ExpertError("同名 Workspace 已绑定到其他来源", 409)
    return put(db, "release", release["id"], {**release, "at": now()})


def workspace_archive(release):
    design = release["design"]
    stages, agents, previous = [], set(), None
    for stage in design["stages"]:
        agent = stage["runner"]
        agents.add(agent)
        steps = []
        for step in stage["steps"]:
            parameters = {"instruction": step["instruction"], "output": step["output"], "taskInput": "${taskInput}"}
            if previous is not None:
                parameters["previous"] = previous
            previous = "${upstream." + stage["id"] + "." + step["id"] + ".results}"
            steps.append({"id": step["id"], "skill": "skills/" + step["skill"] + "/SKILL.md", "parameters": parameters})
        stages.append({"id": stage["id"], "agent": "agents/" + agent + ".md", "steps": steps})
    documents = {"expert.yaml": yaml.safe_dump({"name": release["id"], "description": design["title"]}, allow_unicode=True),
                 "expert.md": "执行经确认的流程：" + design["title"] + "\n",
                 "workflow.yaml": yaml.safe_dump({"stages": stages}, sort_keys=False, allow_unicode=True),
                 "design.json": json.dumps(design, indent=2, ensure_ascii=False) + "\n"}
    for runner in sorted(agents):
        documents["agents/" + runner + ".md"] = "---\nrunner: " + runner + "\n---\n执行当前 Stage 的业务步骤。\n"
    for name, content in release["skills"].items():
        documents["skills/" + name + "/SKILL.md"] = "---\nname: " + name + "\ndescription: 已发布的流程步骤资源\n---\n\n" + content + "\n"
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        for path, content in sorted(documents.items()):
            archive.writestr(zipfile.ZipInfo(path), content.encode(), compress_type=zipfile.ZIP_DEFLATED)
    return buffer.getvalue()
