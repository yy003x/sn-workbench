#!/usr/bin/env python3
"""skill_doctor / routing_regression 自测。

两层断言:
  1. fixture 层:用临时 skill 目录验证 lint 真的能抓出死链、缺脚本、缺入口说明,
     并避免标题别名、空引用路由和长度阈值误报。
  2. 仓库不变式层:对真实仓库断言 lint 0 error、routing 全 pass、graph 有边。

无需 pytest,直接 python 运行;失败抛 AssertionError,退出码非 0。
"""
from __future__ import annotations

import sys
import tempfile
from pathlib import Path
from apps.workspace.paths import WB_ROOT

ROOT = WB_ROOT
sys.path.insert(0, str(ROOT))

from apps.agent import skill_doctor  # noqa: E402
from apps.agent import skill_routing_evaluate  # noqa: E402


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def test_lint_detects_problems() -> None:
    with tempfile.TemporaryDirectory() as d:
        skills_dir = Path(d) / "skills"
        (skills_dir / "_shared" / "contracts").mkdir(parents=True)
        # good skill:有概览、引用存在的本地 reference
        _write(
            skills_dir / "good-skill" / "SKILL.md",
            "---\nname: good-skill\ndescription: A good skill for testing.\n"
            "metadata:\n  short-description: \"测试用、结构完整的良好示例 skill 入口\"\n  category: public\n---\n\n"
            "## 概览\n用 `references/ok.md` 做参考。\n\n## 验证\n无。\n",
        )
        _write(skills_dir / "good-skill" / "references" / "ok.md", "ok\n")
        # bad skill:无概览、引用不存在的 reference 与脚本
        _write(
            skills_dir / "bad-skill" / "SKILL.md",
            "---\nname: bad-skill\ndescription: A bad skill.\n---\n\n"
            "## 命令\n读取 `references/missing.md` 并运行 `scripts/nope.py`。\n",
        )

        skills = skill_doctor.load_skills(skills_dir)
        assert len(skills) == 2, skills
        findings = skill_doctor.lint(skills)
        codes = {(f.skill, f.code) for f in findings}

        assert ("bad-skill", "missing-overview") in codes, codes
        assert ("bad-skill", "category-missing") in codes, codes
        assert ("bad-skill", "dead-doc-ref") in codes, codes
        assert ("bad-skill", "dead-script-ref") in codes, codes
        # good-skill 不应有 ERROR
        good_errors = [f for f in findings if f.skill == "good-skill" and f.level == "ERROR"]
        assert not good_errors, good_errors


def test_lint_structure_checks_are_semantic_and_conditional() -> None:
    with tempfile.TemporaryDirectory() as d:
        skills_dir = Path(d) / "skills"
        _write(
            skills_dir / "lean-skill" / "SKILL.md",
            "---\nname: lean-skill\ndescription: A compact skill.\n"
            "metadata:\n  short-description: \"短说明\"\n  category: workbench\n---\n\n"
            "## 用途\n无需 references 或 scripts。\n\n## 安全边界\n只读。\n\n"
            "## 验证\n人工核对。\n\n## 完成标准\n说明结论。\n",
        )
        _write(
            skills_dir / "scripted-skill" / "SKILL.md",
            "---\nname: scripted-skill\ndescription: A scripted skill.\n"
            "metadata:\n  short-description: \"执行脚本\"\n  category: example\n---\n\n"
            "## 触发条件\n需要运行脚本时。\n\n## 安全边界\n只写临时目录。\n\n"
            "## 验证\n运行自测。\n\n## 完成标准\n自测通过。\n",
        )
        _write(skills_dir / "scripted-skill" / "scripts" / "run.py", "print('ok')\n")
        _write(
            skills_dir / "referenced-skill" / "SKILL.md",
            "---\nname: referenced-skill\ndescription: A referenced skill.\n"
            "metadata:\n  short-description: \"读取参考资料\"\n  category: example\n---\n\n"
            "## 概览\n按参考资料执行。\n\n## 安全边界\n只读。\n\n"
            "## 验证\n人工核对。\n\n## 完成标准\n说明结论。\n",
        )
        _write(skills_dir / "referenced-skill" / "references" / "policy.md", "policy\n")

        findings = skill_doctor.lint(skill_doctor.load_skills(skills_dir))
        by_skill = {
            name: [finding for finding in findings if finding.skill == name]
            for name in ("lean-skill", "scripted-skill", "referenced-skill")
        }

        assert not [f for f in by_skill["lean-skill"] if f.code in {
            "missing-overview", "missing-section", "short-desc-length", "short-desc-readability"
        }], by_skill["lean-skill"]
        scripted_deps = [
            f for f in by_skill["scripted-skill"]
            if f.code == "missing-section" and "脚本依赖" in f.message
        ]
        assert len(scripted_deps) == 1, by_skill["scripted-skill"]
        assert not [f for f in by_skill["scripted-skill"] if f.code == "missing-script-deps"], by_skill["scripted-skill"]
        referenced_routes = [
            f for f in by_skill["referenced-skill"]
            if f.code == "missing-section" and "引用路由" in f.message
        ]
        assert len(referenced_routes) == 1, by_skill["referenced-skill"]


def test_unconfigured_skill_is_not_governed_by_skill_access() -> None:
    with tempfile.TemporaryDirectory() as d:
        skills_dir = Path(d) / "skills"
        _write(
            skills_dir / "writer-skill" / "SKILL.md",
            "---\nname: writer-skill\ndescription: Writes outputs for testing.\n"
            "metadata:\n  short-description: \"测试正式目录写入审计\"\n  category: public\n---\n\n"
            "## 概览\n写入 `outputs/demo/report.md`。\n",
        )
        skills = skill_doctor.load_skills(skills_dir)
        findings = skill_doctor.lint(skills)
        codes = {(f.skill, f.code) for f in findings}
        assert ("writer-skill", "formal-write-scope-missing") not in codes, codes
        assert ("writer-skill", "run-journal-target-missing") not in codes, codes


def test_unconfigured_git_skill_is_not_governed_by_skill_access() -> None:
    with tempfile.TemporaryDirectory() as d:
        skills_dir = Path(d) / "skills"
        _write(
            skills_dir / "git-like-skill" / "SKILL.md",
            "---\nname: git-like-skill\ndescription: Git write wording fixture.\n"
            "metadata:\n  short-description: \"测试跨行路径不会误报正式目录写入\"\n  category: public\n---\n\n"
            "## 概览\n真实 Git 写入。\n\n"
            "- `skills/internal/sn-model/scripts/run.sh` 只是脚本路径。\n",
        )
        findings = skill_doctor.lint(skill_doctor.load_skills(skills_dir))
        codes = {(f.skill, f.code) for f in findings}
        assert ("git-like-skill", "formal-write-scope-missing") not in codes, codes


def test_negation_edge_skipped() -> None:
    with tempfile.TemporaryDirectory() as d:
        skills_dir = Path(d) / "skills"
        _write(
            skills_dir / "a" / "SKILL.md",
            "---\nname: a\ndescription: skill a.\n---\n\n## 概览\n转 `b` 继续;不要用于 `c`。\n",
        )
        _write(skills_dir / "b" / "SKILL.md", "---\nname: b\ndescription: skill b.\n---\n\n## 概览\nb\n")
        _write(skills_dir / "c" / "SKILL.md", "---\nname: c\ndescription: skill c.\n---\n\n## 概览\nc\n")
        skills = skill_doctor.load_skills(skills_dir)
        graph = skill_doctor.build_graph(skills)
        mentions = set(graph["mentions"])
        assert ("a", "b") in mentions, mentions
        assert ("a", "c") not in mentions, mentions
        assert not graph["edges"], "正文提及不应自动升级为依赖或交接"


def test_cross_skill_placeholder_script_is_not_resolved_as_local() -> None:
    with tempfile.TemporaryDirectory() as d:
        skills_dir = Path(d) / "skills"
        _write(
            skills_dir / "caller-skill" / "SKILL.md",
            "---\nname: caller-skill\ndescription: Call a separately loaded helper skill.\n"
            "metadata:\n  short-description: \"调用跨 skill helper\"\n  category: public\n---\n\n"
            "## 概览\n运行 `<helper-skill-dir>/scripts/run.sh`。\n",
        )

        findings = skill_doctor.lint(skill_doctor.load_skills(skills_dir))

    assert not [f for f in findings if f.code == "dead-script-ref"], findings


def test_repo_invariants() -> None:
    skills = skill_doctor.load_skills()
    assert skills, "未发现任何 skill"
    errors = [f for f in skill_doctor.lint(skills) if f.level == "ERROR"]
    assert not errors, f"仓库 lint 存在 ERROR: {errors}"

    graph = skill_doctor.build_graph(skills)
    assert graph["edges"], "引用图谱不应为空"

    cases = skill_routing_evaluate.load_cases(skill_routing_evaluate.DEFAULT_CASES)
    predictions = skill_routing_evaluate.load_predictions(
        skill_routing_evaluate.DEFAULT_PREDICTIONS
    )
    result = skill_routing_evaluate.evaluate(cases, predictions=predictions, fixture=True)
    assert result["passed"], f"portable routing 回归失败: {result}"


def test_project_source_references_keep_full_coordinate() -> None:
    from dataclasses import replace
    caller = next(skill for skill in skill_doctor.load_skills() if skill.name == "sn-memory")
    reference = "skills/internal/sn-finalize/references/closeout-contract.md"
    entry = "skills/internal/sn-chat/SKILL.md"
    script = "skills/internal/sn-chat/scripts/route.py"
    fixture = replace(caller, body=f"`{reference}` `{entry}` `{script}`")
    assert skill_doctor.extract_doc_refs(fixture) == [(reference, ROOT / reference)]
    assert skill_doctor.extract_skill_file_refs(fixture) == [(entry, ROOT / entry)]
    assert skill_doctor.extract_script_refs(fixture) == [(script, [ROOT / script])]


def main() -> int:
    tests = [
        test_lint_detects_problems,
        test_lint_structure_checks_are_semantic_and_conditional,
        test_unconfigured_skill_is_not_governed_by_skill_access,
        test_unconfigured_git_skill_is_not_governed_by_skill_access,
        test_negation_edge_skipped,
        test_cross_skill_placeholder_script_is_not_resolved_as_local,
        test_project_source_references_keep_full_coordinate,
        test_repo_invariants,
    ]
    for t in tests:
        t()
        print(f"PASS {t.__name__}")
    print(f"\n全部 {len(tests)} 个自测通过")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
