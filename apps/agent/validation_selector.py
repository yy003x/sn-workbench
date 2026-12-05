"""Select and run the smallest registered validation set for explicit changed files.

The policy is a versioned machine contract.  It maps repository-relative path
patterns to fixed check identifiers; it deliberately does not contain shell
commands.  The command registry below is the only execution surface.
"""

from __future__ import annotations

import argparse
from dataclasses import dataclass
from fnmatch import fnmatchcase
import hashlib
import json
from pathlib import Path, PurePosixPath
import re
import shlex
import subprocess
import sys
from typing import Iterable, Sequence

from apps.agent import skill_scope
from apps.workspace.config_layers import ConfigLayerError, load_document
from apps.workspace.config_store import load_machine_config
from apps.workspace.paths import WB_ROOT


CONFIG_RELATIVE_PATH = Path("apps/agent/conf/validation-selection.yaml")
SCHEMA_RELATIVE_PATH = Path(
    "apps/agent/conf/schemas/validation-selection.schema.json"
)
TIERS = ("changed", "contract")
TIER_ORDER = {tier: index for index, tier in enumerate(TIERS)}
IDENTIFIER_RE = re.compile(r"^[a-z][a-z0-9-]*$")
WB_SOURCE_PATTERN_RE = re.compile(r"^(?:skills/(?:public|internal)|public|workbench)/((?:wb|sn)-[a-z0-9-]+)/(.*)$")


class ValidationSelectionError(ValueError):
    """Raised when the machine policy or requested file set is invalid."""


def _display_path(path: Path, *, root: Path) -> str:
    """Render a repository-relative path when possible without changing its target."""

    try:
        return path.resolve(strict=False).relative_to(root.resolve(strict=False)).as_posix()
    except ValueError:
        return str(path)


@dataclass(frozen=True)
class SelectionRule:
    identifier: str
    paths: tuple[str, ...]
    checks: tuple[str, ...]
    tier: str


@dataclass(frozen=True)
class ValidationPolicy:
    root: Path
    config_path: Path
    schema_path: Path
    defaults: SelectionRule
    rules: tuple[SelectionRule, ...]


@dataclass(frozen=True)
class ValidationCommand:
    identifier: str
    argv: tuple[str, ...]

    def as_dict(self) -> dict[str, object]:
        return {
            "id": self.identifier,
            "argv": list(self.argv),
            "display": shlex.join(self.argv),
        }


@dataclass(frozen=True)
class ValidationSelection:
    root: Path
    policy: ValidationPolicy
    files: tuple[str, ...]
    matched_rules: tuple[str, ...]
    unmatched_files: tuple[str, ...]
    checks: tuple[str, ...]
    check_files: dict[str, tuple[str, ...]]
    tier: str

    def as_dict(self, *, include_commands: bool = True) -> dict[str, object]:
        payload: dict[str, object] = {
            "schema_version": 1,
            "repo": _display_path(self.root, root=self.root),
            "config": _display_path(self.policy.config_path, root=self.root),
            "files": list(self.files),
            "matched_rules": list(self.matched_rules),
            "unmatched_files": list(self.unmatched_files),
            "tier": self.tier,
            "checks": list(self.checks),
            "full_repo_check": {
                "automatic": False,
                "available_with": "run --full-repo",
            },
        }
        if include_commands:
            payload["commands"] = [
                command.as_dict() for command in build_commands(self)
            ]
        return payload


@dataclass(frozen=True)
class CommandResult:
    command: ValidationCommand
    returncode: int
    stdout: str
    stderr: str

    def as_dict(self) -> dict[str, object]:
        return {
            **self.command.as_dict(),
            "returncode": self.returncode,
            "ok": self.returncode == 0,
        }


def _repo_root(value: str | Path | None = None) -> Path:
    root = Path(value or WB_ROOT).expanduser().resolve(strict=False)
    if not root.is_dir():
        raise ValidationSelectionError(f"repository 不存在: {root}")
    return root


def _validate_pattern(value: object, *, field: str) -> str:
    pattern = str(value or "").strip()
    if not pattern:
        raise ValidationSelectionError(f"{field} 必须是非空仓库相对路径 pattern")
    path = PurePosixPath(pattern)
    if path.is_absolute() or ".." in path.parts or "\\" in pattern:
        raise ValidationSelectionError(f"{field} 必须是安全的仓库相对路径 pattern")
    return pattern


def _require_keys(
    value: dict[object, object],
    *,
    field: str,
    allowed: set[str],
    required: set[str],
) -> None:
    keys = {str(key) for key in value}
    unknown = sorted(keys - allowed)
    if unknown:
        raise ValidationSelectionError(f"{field} 包含未知字段: {', '.join(unknown)}")
    missing = sorted(required - keys)
    if missing:
        raise ValidationSelectionError(f"{field} 缺少字段: {', '.join(missing)}")


def _parse_rule(value: object, *, field: str, known_checks: set[str]) -> SelectionRule:
    if not isinstance(value, dict):
        raise ValidationSelectionError(f"{field} 必须是 object")
    _require_keys(
        value,
        field=field,
        allowed={"id", "paths", "tier", "checks"},
        required={"id", "paths", "tier", "checks"},
    )
    identifier = str(value.get("id") or field).strip()
    if not IDENTIFIER_RE.fullmatch(identifier):
        raise ValidationSelectionError(
            f"{field}.id 必须是小写字母开头的小写字母、数字或连字符标识"
        )
    raw_paths = value.get("paths")
    if not isinstance(raw_paths, list) or not raw_paths:
        raise ValidationSelectionError(f"{field}.paths 必须是非空数组")
    paths = tuple(
        _validate_pattern(item, field=f"{field}.paths[{index}]")
        for index, item in enumerate(raw_paths)
    )
    if len(paths) != len(set(paths)):
        raise ValidationSelectionError(f"{field}.paths 必须是无重复数组")
    raw_checks = value.get("checks")
    if not isinstance(raw_checks, list) or not raw_checks:
        raise ValidationSelectionError(f"{field}.checks 必须是非空数组")
    checks = tuple(str(item or "").strip() for item in raw_checks)
    if not all(checks) or len(checks) != len(set(checks)):
        raise ValidationSelectionError(f"{field}.checks 必须是无重复的非空 check id 数组")
    unknown = sorted(set(checks) - known_checks)
    if unknown:
        raise ValidationSelectionError(
            f"{field}.checks 引用了未登记 check id: {', '.join(unknown)}"
        )
    tier = str(value.get("tier") or "").strip()
    if tier not in TIER_ORDER:
        raise ValidationSelectionError(f"{field}.tier 必须是: {', '.join(TIERS)}")
    return SelectionRule(identifier=identifier, paths=paths, checks=checks, tier=tier)


def _parse_defaults(value: object, *, known_checks: set[str]) -> SelectionRule:
    if not isinstance(value, dict):
        raise ValidationSelectionError("defaults 必须是 object")
    _require_keys(
        value,
        field="defaults",
        allowed={"tier", "checks"},
        required={"tier", "checks"},
    )
    return _parse_rule(
        {"id": "defaults", "paths": ["*"], **value},
        field="defaults",
        known_checks=known_checks,
    )


def _expand_source_paths(
    rule: SelectionRule,
    *,
    root: Path,
) -> SelectionRule:
    """Resolve project-scoped paths and registered wb-* Source aliases."""

    try:
        registered = skill_scope.load_identities(
            root / "configs" / "skills.yaml",
            root=root,
        )
    except (skill_scope.SkillScopeError, OSError) as exc:
        raise ValidationSelectionError(f"无法依据 Skill 注册表选择验证：{exc}") from exc
    paths = [pattern for pattern in rule.paths if not pattern.startswith("<project>/")]
    for pattern in rule.paths:
        if pattern.startswith("<project>/"):
            projects = skill_scope.configured_project_ids(root / "configs" / "projects")
            paths.extend(pattern.replace("<project>", name, 1) for name in sorted(projects))
            continue
        match = WB_SOURCE_PATTERN_RE.fullmatch(pattern)
        if match is None or match.group(1) not in registered:
            continue
        name, suffix = match.groups()
        for source_root in ("skills/internal", "skills/public", "workbench", "public"):
            alias = f"{source_root}/{name}/{suffix}"
            if alias not in paths:
                paths.append(alias)
    return SelectionRule(
        identifier=rule.identifier,
        paths=tuple(paths),
        checks=rule.checks,
        tier=rule.tier,
    )


def load_policy(
    root: str | Path | None = None,
    *,
    config_path: str | Path | None = None,
    schema_path: str | Path | None = None,
) -> ValidationPolicy:
    """Load and validate the versioned machine policy for one repository."""

    repository = _repo_root(root)
    actual_config = Path(config_path or (repository / CONFIG_RELATIVE_PATH)).resolve(
        strict=False
    )
    actual_schema = Path(schema_path or (repository / SCHEMA_RELATIVE_PATH)).resolve(
        strict=False
    )
    try:
        schema = json.loads(actual_schema.read_text(encoding="utf-8"))
        if (
            not isinstance(schema, dict)
            or schema.get("title") != "Workbench validation selection policy"
        ):
            raise ValidationSelectionError(f"schema 无效: {actual_schema}")
        if config_path is None and repository == WB_ROOT.resolve(strict=False):
            payload = load_machine_config("validation-selection").data
        else:
            payload = load_document(actual_config)
    except (ConfigLayerError, OSError, ValueError) as exc:
        if isinstance(exc, ValidationSelectionError):
            raise
        raise ValidationSelectionError(
            f"无法加载 validation selection contract: {exc}"
        ) from exc
    if not isinstance(payload, dict):
        raise ValidationSelectionError("validation selection contract 根节点必须是 object")
    _require_keys(
        payload,
        field="validation selection contract",
        allowed={"schema_version", "defaults", "rules"},
        required={"schema_version", "defaults", "rules"},
    )
    if payload.get("schema_version") != 1:
        raise ValidationSelectionError("schema_version 必须是 1")

    known_checks = set(_CHECK_BUILDERS)
    defaults = _parse_defaults(payload.get("defaults"), known_checks=known_checks)
    raw_rules = payload.get("rules")
    if not isinstance(raw_rules, list):
        raise ValidationSelectionError("rules 必须是数组")
    rules = tuple(
        _expand_source_paths(
            _parse_rule(item, field=f"rules[{index}]", known_checks=known_checks),
            root=repository,
        )
        for index, item in enumerate(raw_rules)
    )
    identifiers = [rule.identifier for rule in rules]
    if len(identifiers) != len(set(identifiers)):
        raise ValidationSelectionError("rules.id 必须全局唯一")
    return ValidationPolicy(
        root=repository,
        config_path=actual_config,
        schema_path=actual_schema,
        defaults=defaults,
        rules=rules,
    )


def normalize_files(root: str | Path, files: Iterable[str | Path]) -> tuple[str, ...]:
    """Normalize explicit task-owned files and reject paths outside the repository."""

    repository = _repo_root(root)
    normalized: list[str] = []
    for raw in files:
        text = str(raw).strip()
        if not text:
            raise ValidationSelectionError("--file 不允许为空")
        candidate = Path(text).expanduser()
        if not candidate.is_absolute():
            candidate = repository / candidate
        resolved = candidate.resolve(strict=False)
        try:
            relative = resolved.relative_to(repository)
        except ValueError as exc:
            raise ValidationSelectionError(
                f"验证文件必须位于 repository 内: {text}"
            ) from exc
        rendered = relative.as_posix()
        if rendered in {"", "."}:
            raise ValidationSelectionError("验证文件不能是 repository 根目录")
        if rendered not in normalized:
            normalized.append(rendered)
    if not normalized:
        raise ValidationSelectionError("至少需要一个 --file；不会从整个工作区自动推断")
    return tuple(normalized)


def _matches(path: str, pattern: str) -> bool:
    return fnmatchcase(path, pattern)


def select_files(
    files: Iterable[str | Path],
    *,
    root: str | Path | None = None,
    policy: ValidationPolicy | None = None,
) -> ValidationSelection:
    actual_policy = policy or load_policy(root)
    normalized_files = normalize_files(actual_policy.root, files)
    checks: list[str] = list(actual_policy.defaults.checks)
    check_files: dict[str, list[str]] = {
        check: list(normalized_files) for check in actual_policy.defaults.checks
    }
    matched_rules: list[str] = []
    matched_files: set[str] = set()
    tier = actual_policy.defaults.tier
    for rule in actual_policy.rules:
        covered = [
            path
            for path in normalized_files
            if any(_matches(path, pattern) for pattern in rule.paths)
        ]
        if not covered:
            continue
        matched_rules.append(rule.identifier)
        matched_files.update(covered)
        if TIER_ORDER[rule.tier] > TIER_ORDER[tier]:
            tier = rule.tier
        for check in rule.checks:
            if check not in checks:
                checks.append(check)
                check_files[check] = []
            for path in covered:
                if path not in check_files[check]:
                    check_files[check].append(path)
    return ValidationSelection(
        root=actual_policy.root,
        policy=actual_policy,
        files=normalized_files,
        matched_rules=tuple(matched_rules),
        unmatched_files=tuple(path for path in normalized_files if path not in matched_files),
        checks=tuple(checks),
        check_files={key: tuple(value) for key, value in check_files.items()},
        tier=tier,
    )


def _existing_files(selection: ValidationSelection, check_id: str, suffix: str) -> list[str]:
    return [
        path
        for path in selection.check_files.get(check_id, ())
        if path.endswith(suffix) and (selection.root / path).is_file()
    ]


def _agent_run(selection: ValidationSelection, *args: str) -> tuple[str, ...]:
    return (str(selection.root / ".bin" / "agent_python"), *args)


def _skill_source_relative(selection: ValidationSelection, name: str) -> str:
    try:
        identities = skill_scope.load_identities(
            selection.root / "configs" / "skills.yaml",
            root=selection.root,
        )
        identity = identities[name]
        return identity.source.relative_to(selection.root).as_posix()
    except (KeyError, ValueError, skill_scope.SkillScopeError) as exc:
        raise ValidationSelectionError(
            f"无法从 configs/skills.yaml 解析 Skill Source: {name}: {exc}"
        ) from exc


def _skill_discover_check(check_id: str, skill: str):
    def build(selection: ValidationSelection) -> tuple[ValidationCommand, ...]:
        source = _skill_source_relative(selection, skill)
        return (
            ValidationCommand(
                check_id,
                _agent_run(
                    selection,
                    "-m",
                    "unittest",
                    "discover",
                    "-s",
                    f"{source}/tests",
                    "-p",
                    "test_*.py",
                ),
            ),
        )

    return build


def _build_git_diff_check(selection: ValidationSelection) -> tuple[ValidationCommand, ...]:
    paths = selection.check_files["git-diff-check"]
    return (
        ValidationCommand("git-diff-check-working-tree", ("git", "diff", "--check", "--", *paths)),
        ValidationCommand("git-diff-check-index", ("git", "diff", "--cached", "--check", "--", *paths)),
    )


def _build_shell_syntax(selection: ValidationSelection) -> tuple[ValidationCommand, ...]:
    paths = _existing_files(selection, "shell-syntax", ".sh")
    if not paths:
        return ()
    return (ValidationCommand("shell-syntax", ("bash", "-n", *paths)),)


def _build_python_compile(selection: ValidationSelection) -> tuple[ValidationCommand, ...]:
    paths = _existing_files(selection, "python-compile", ".py")
    if not paths:
        return ()
    return (
        ValidationCommand(
            "python-compile",
            _agent_run(selection, "-m", "py_compile", *paths),
        ),
    )


def _fixed_agent_check(check_id: str, *args: str):
    def build(selection: ValidationSelection) -> tuple[ValidationCommand, ...]:
        return (ValidationCommand(check_id, _agent_run(selection, *args)),)

    return build


def _build_config_doctor(selection: ValidationSelection) -> tuple[ValidationCommand, ...]:
    return (
        ValidationCommand(
            "config-doctor",
            _agent_run(selection, "config-doctor", "--json"),
        ),
    )


def _build_wb_chat_routing_tests(
    selection: ValidationSelection,
) -> tuple[ValidationCommand, ...]:
    source = _skill_source_relative(selection, "sn-chat")
    return (
        ValidationCommand(
            "wb-chat-portable-tests",
            _agent_run(
                selection,
                "-m",
                "unittest",
                "discover",
                "-s",
                f"{source}/tests",
            ),
        ),
        ValidationCommand(
            "wb-chat-routing-tests",
            _agent_run(
                selection,
                              "-m",
                "unittest",
                "apps.agent.tests.test_skill_router",
                "apps.agent.tests.test_chat_router",
                "apps.agent.tests.test_skill_routing_evaluate",
                "apps.api.tests.test_session_context",
            ),
        ),
        ValidationCommand(
            "wb-chat-portable-evaluation",
            _agent_run(
                selection,
                              "-m",
                "apps.agent.skill_routing_evaluate",
                "--fixture",
            ),
        ),
    )


def _build_agent_instruction_loading(
    selection: ValidationSelection,
) -> tuple[ValidationCommand, ...]:
    return (
        ValidationCommand(
            "agent-instruction-loading",
            _agent_run(
                selection,
                              "-m",
                "apps.agent.instruction_loading",
                "--check",
            ),
        ),
    )


def _build_rules_control_plane_tests(
    selection: ValidationSelection,
) -> tuple[ValidationCommand, ...]:
    return (
        ValidationCommand(
            "rules-manager-tests",
            _agent_run(
                selection,
                              "-m",
                "unittest",
                "apps.agent.tests.test_rules_manager",
            ),
        ),
        ValidationCommand(
            "rules-doctor",
            _agent_run(selection, "sn-rules", "doctor", "--scope", "all", "--json"),
        ),
    )


def _build_wb_finalize_learning_tests(
    selection: ValidationSelection,
) -> tuple[ValidationCommand, ...]:
    return (
        ValidationCommand(
            "wb-finalize-tests",
            _agent_run(
                selection,
                              "-m",
                "unittest",
                "apps.agent.tests.test_finalize",
                "apps.agent.tests.test_terminal_receipts",
            ),
        ),
        ValidationCommand(
            "wb-learning-tests",
            _agent_run(
                selection,
                "-m",
                "unittest",
                "apps.agent.tests.test_learning",
                "apps.agent.tests.test_learning_evidence",
                "apps.agent.tests.test_learning_promotion",
                "apps.agent.tests.test_learning_store",
                "apps.agent.tests.test_session_history",
                "apps.agent.tests.test_governance_review",
            ),
        ),
        ValidationCommand(
            "wb-finalize-doctor",
            _agent_run(selection, "sn-finalize", "doctor"),
        ),
        ValidationCommand(
            "wb-learning-check",
            _agent_run(selection, "sn-learning", "check"),
        ),
    )


def _build_weekly_governance_data_tests(
    selection: ValidationSelection,
) -> tuple[ValidationCommand, ...]:
    commands = [
        ValidationCommand(
            "weekly-governance-adapter-tests",
            _agent_run(
                selection,
                "-m",
                "unittest",
                "apps.workspace.tests.test_lifecycle",
                "apps.workspace.tests.test_weekly_governance",
                "apps.agent.tests.test_training_adapter",
                "apps.agent.tests.test_memory_manager",
                "apps.agent.tests.test_finalize_backfill",
            ),
        )
    ]
    for skill in ("sn-lifecycle", "sn-training", "sn-memory", "sn-knowledge"):
        source = _skill_source_relative(selection, skill)
        commands.append(
            ValidationCommand(
                f"{skill}-portable-tests",
                _agent_run(
                    selection,
                    "-m",
                    "unittest",
                    "discover",
                    "-s",
                    f"{source}/tests",
                    "-p",
                    "test_*.py",
                ),
            )
        )
    return tuple(commands)


def _build_skill_control_plane_tests(
    selection: ValidationSelection,
) -> tuple[ValidationCommand, ...]:
    return (
        ValidationCommand(
            "skill-source-profiles",
            _agent_run(selection, "-m", "apps.agent.skill_doctor", "profiles", "--json"),
        ),
        ValidationCommand(
            "skill-control-plane-validate",
            _agent_run(
                selection,
                "-m",
                "apps.agent.skill_control_plane",
                "validate",
            ),
        ),
        ValidationCommand(
            "skill-control-plane-generated",
            _agent_run(
                selection,
                "-m",
                "apps.agent.skill_control_plane",
                "check-generated",
            ),
        ),
        ValidationCommand(
            "portable-stage-contracts",
            _agent_run(
                selection,
                "-m",
                "apps.agent.portable_stages",
                "validate",
            ),
        ),
        ValidationCommand(
            "skill-execution-policy",
            _agent_run(
                selection,
                              "-m",
                "apps.agent.skill_execution",
                "validate",
            ),
        ),
        ValidationCommand(
            "skill-index-check",
            _agent_run(selection, "-m", "apps.agent.skill_index", "--check"),
        ),
        ValidationCommand(
            "skill-projection-doctor",
            _agent_run(
                selection,
                "-m",
                "apps.agent.skill_governance",
                "doctor",
                "--json",
            ),
        ),
        ValidationCommand(
            "skill-router-check",
            _agent_run(selection, "-m", "apps.agent.skill_router", "--check"),
        ),
        ValidationCommand(
            "skill-doctor-lint",
            _agent_run(selection, "-m", "apps.agent.skill_doctor", "lint"),
        ),
        ValidationCommand(
            "skill-doctor-selftest",
            _agent_run(selection, "-m", "apps.agent.skill_doctor_selftest"),
        ),
        ValidationCommand(
            "skill-control-plane-tests",
            _agent_run(
                selection,
                "-m",
                "unittest",
                "apps.agent.tests.test_skill_control_plane",
                "apps.agent.tests.test_host_execution",
                "apps.agent.tests.test_stage_entry",
                "apps.agent.tests.test_portable_stages",
                "apps.agent.tests.test_skill_execution",
                "apps.agent.tests.test_wb_model_dispatch",
                "apps.agent.tests.test_skill_router",
                "apps.agent.tests.test_skill_governance",
                "apps.agent.tests.test_wb_create_skill_scaffold",
                "apps.workspace.tests.test_skill_config",
                "apps.workspace.tests.test_entry_surface",
                "apps.workspace.tests.test_project_scope_allowlist",
                "apps.api.tests.test_workbench_skills",
            ),
        ),
        ValidationCommand(
            "public-skill-portability-tests",
            _agent_run(
                selection,
                "-m",
                "unittest",
                "apps.agent.tests.test_public_skill_portability",
            ),
        ),
    )


def _build_scheduler_control_plane_tests(
    selection: ValidationSelection,
) -> tuple[ValidationCommand, ...]:
    return (
        ValidationCommand(
            "scheduler-control-plane-tests",
            _agent_run(
                selection,
                              "-m",
                "unittest",
                "apps.schedule.tests.test_task_integration",
                "apps.schedule.tests.test_model_dependencies",
            ),
        ),
        ValidationCommand(
            "scheduler-doctor",
            _agent_run(
                selection,
                              "-m",
                "apps.schedule.cli",
                "doctor",
                "--json",
            ),
        ),
    )


def _build_full_repo(selection: ValidationSelection) -> tuple[ValidationCommand, ...]:
    return (ValidationCommand("repo-quick", ("bash", "scripts/validate.sh", "--quick")),)


def _build_wb_repo_tests(selection: ValidationSelection) -> tuple[ValidationCommand, ...]:
    source = _skill_source_relative(selection, "wb-repo")
    return (
        ValidationCommand(
            "wb-repo-skill-tests",
            _agent_run(
                selection,
                "-m",
                "unittest",
                "discover",
                "-s",
                f"{source}/tests",
                "-p",
                "test_*.py",
            ),
        ),
        ValidationCommand(
            "wb-repo-adapter-tests",
            _agent_run(
                selection,
                "-m",
                "unittest",
                "apps.agent.tests.test_wb_repo_adapter",
            ),
        ),
    )


_CHECK_BUILDERS = {
    "git-diff-check": _build_git_diff_check,
    "shell-syntax": _build_shell_syntax,
    "python-compile": _build_python_compile,
    "wb-git-helper-tests": _fixed_agent_check(
        "wb-git-helper-tests", "-m", "unittest", "apps.agent.tests.test_wb_git_helpers"
    ),
    "wb-model-dispatch-tests": _fixed_agent_check(
        "wb-model-dispatch-tests",
              "-m",
        "unittest",
        "apps.agent.tests.test_skill_execution",
        "apps.agent.tests.test_wb_model_dispatch",
    ),
    "skill-execution-policy": _fixed_agent_check(
        "skill-execution-policy", "-m", "apps.agent.skill_execution", "validate"
    ),
    "skill-control-plane-tests": _build_skill_control_plane_tests,
    "scheduler-control-plane-tests": _build_scheduler_control_plane_tests,
    "wb-chat-routing-tests": _build_wb_chat_routing_tests,
    "execution-grant-tests": _fixed_agent_check(
        "execution-grant-tests",
              "-m",
        "unittest",
        "apps.agent.tests.test_execution_grant",
        "apps.api.tests.test_session_context",
    ),
    "rules-control-plane-tests": _build_rules_control_plane_tests,
    "agent-instruction-loading": _build_agent_instruction_loading,
    "wb-finalize-learning-tests": _build_wb_finalize_learning_tests,
    "weekly-governance-data-tests": _build_weekly_governance_data_tests,
    "wb-repo-tests": _build_wb_repo_tests,
    "wb-create-skill-tests": _skill_discover_check(
        "wb-create-skill-tests", "sn-create-skill"
    ),
    "wb-subagent-tests": _skill_discover_check("wb-subagent-tests", "sn-subagent"),
    "wb-plan-tests": _skill_discover_check("wb-plan-tests", "wb-plan"),
    "wb-work-tests": _skill_discover_check("wb-work-tests", "wb-work"),
    "wb-instruction-tests": _skill_discover_check(
        "wb-instruction-tests", "wb-instruction"
    ),
    "validation-selection-contract": _fixed_agent_check(
        "validation-selection-contract",
              "-m",
        "apps.agent.validation_selector",
        "validate",
        "--json",
    ),
    "validation-selector-tests": _fixed_agent_check(
        "validation-selector-tests",
              "-m",
        "unittest",
        "apps.agent.tests.test_validation_selector",
    ),
    "agent-run-smoke": _fixed_agent_check("agent-run-smoke", "--print-python"),
    "workspace-layout": _fixed_agent_check(
        "workspace-layout", "-m", "apps.workspace.cli.validate_root_layout"
    ),
    "config-doctor": _build_config_doctor,
}


def build_commands(
    selection: ValidationSelection,
    *,
    include_full_repo: bool = False,
) -> tuple[ValidationCommand, ...]:
    commands: list[ValidationCommand] = []
    for check in selection.checks:
        commands.extend(_CHECK_BUILDERS[check](selection))
    if include_full_repo:
        commands.extend(_build_full_repo(selection))
    return tuple(commands)


def run_selection(
    selection: ValidationSelection,
    *,
    include_full_repo: bool = False,
) -> tuple[CommandResult, ...]:
    results: list[CommandResult] = []
    for command in build_commands(selection, include_full_repo=include_full_repo):
        completed = subprocess.run(
            command.argv,
            cwd=selection.root,
            text=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            check=False,
        )
        results.append(
            CommandResult(
                command=command,
                returncode=completed.returncode,
                stdout=completed.stdout,
                stderr=completed.stderr,
            )
        )
    return tuple(results)


def validation_receipt(
    selection: ValidationSelection,
    results: Sequence[CommandResult],
    *,
    full_repo_requested: bool,
) -> dict[str, object]:
    body: dict[str, object] = {
        "schema_version": 1,
        "contract": "WB_VALIDATION_RECEIPT_V1",
        "status": "passed" if all(item.returncode == 0 for item in results) else "failed",
        "repo": _display_path(selection.root, root=selection.root),
        "files": list(selection.files),
        "tier": selection.tier,
        "checks": list(selection.checks),
        "full_repo_requested": full_repo_requested,
        "results": [
            {
                "id": item.command.identifier,
                "status": "passed" if item.returncode == 0 else "failed",
                "returncode": item.returncode,
            }
            for item in results
        ],
    }
    digest = hashlib.sha256(
        json.dumps(body, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()
    return {**body, "receipt_id": f"vr_{digest[:24]}"}


def _print(payload: dict[str, object], *, as_json: bool) -> None:
    if as_json:
        print(json.dumps(payload, ensure_ascii=False, indent=2))
        return
    for key, value in payload.items():
        print(f"{key}: {value}")


def _selection_from_args(args: argparse.Namespace) -> ValidationSelection:
    return select_files(args.files, root=args.repo)


def cmd_validate(args: argparse.Namespace) -> int:
    try:
        policy = load_policy(args.repo)
    except ValidationSelectionError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2
    payload = {
        "ok": True,
        "config": _display_path(policy.config_path, root=policy.root),
        "schema": _display_path(policy.schema_path, root=policy.root),
        "rule_count": len(policy.rules),
        "check_ids": sorted(_CHECK_BUILDERS),
    }
    _print(payload, as_json=args.json)
    return 0


def cmd_select(args: argparse.Namespace) -> int:
    try:
        selection = _selection_from_args(args)
    except ValidationSelectionError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2
    _print(selection.as_dict(), as_json=args.json)
    return 0


def cmd_run(args: argparse.Namespace) -> int:
    try:
        selection = _selection_from_args(args)
    except ValidationSelectionError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2
    results = run_selection(selection, include_full_repo=args.full_repo)
    for result in results:
        print(f"[{result.command.identifier}] {shlex.join(result.command.argv)}", file=sys.stderr)
        if result.stdout:
            print(result.stdout, end="" if result.stdout.endswith("\n") else "\n", file=sys.stderr)
        if result.stderr:
            print(result.stderr, end="" if result.stderr.endswith("\n") else "\n", file=sys.stderr)
    payload = selection.as_dict(include_commands=False)
    payload.update(
        {
            "full_repo_check_requested": args.full_repo,
            "results": [result.as_dict() for result in results],
            "ok": all(result.returncode == 0 for result in results),
            "validation_receipt": validation_receipt(
                selection,
                results,
                full_repo_requested=args.full_repo,
            ),
        }
    )
    _print(payload, as_json=args.json)
    return 0 if payload["ok"] else 1


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="validation-selector",
        description="Select targeted Workbench validation from explicit task-owned files.",
    )
    parser.add_argument("--repo", default=str(WB_ROOT), help="repository root")
    sub = parser.add_subparsers(dest="command", required=True)
    validate = sub.add_parser("validate", help="validate the selection machine contract")
    validate.add_argument("--json", action="store_true")
    validate.set_defaults(func=cmd_validate)
    for name, func, help_text in (
        ("select", cmd_select, "show selected checks without executing them"),
        ("run", cmd_run, "run selected checks"),
    ):
        command = sub.add_parser(name, help=help_text)
        command.add_argument(
            "--file",
            dest="files",
            action="append",
            required=True,
            help="one explicit task-owned repository-relative file; repeat as needed",
        )
        command.add_argument("--json", action="store_true")
        if name == "run":
            command.add_argument(
                "--full-repo",
                action="store_true",
                help="explicitly append repository-level scripts/validate.sh --quick",
            )
        command.set_defaults(func=func)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(sys.argv[1:] if argv is None else argv)
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())
