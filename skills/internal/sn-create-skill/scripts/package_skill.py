#!/usr/bin/env python3
"""Create a deterministic local Skill bundle and release metadata; never publish it."""

from __future__ import annotations

import argparse
from io import BytesIO
import hashlib
import json
import os
from pathlib import Path
import re
import sys
import tempfile
from typing import Sequence
import zipfile

try:
    from . import validate_skill
except ImportError:  # Existing importlib fixture and direct helper loading.
    import validate_skill


CONTRACT = "PORTABLE_SKILL_RELEASE_V1"
RESULT_CONTRACT = "PORTABLE_SKILL_PACKAGE_RESULT_V1"
VALID_VERSION_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._+-]{0,63}$")
EXCLUDED_DIRS = {".git", "__pycache__", ".pytest_cache", ".mypy_cache", ".ruff_cache"}
EXCLUDED_FILES = {".DS_Store"}
ZIP_TIMESTAMP = (1980, 1, 1, 0, 0, 0)


class PackageError(RuntimeError):
    def __init__(
        self, code: str, message: str, *, validation: dict[str, object] | None = None
    ):
        super().__init__(message)
        self.code = code
        self.validation = validation


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _clean_required(label: str, value: str) -> str:
    cleaned = value.strip()
    if not cleaned:
        raise PackageError("invalid_release_metadata", f"{label} 不能为空")
    return cleaned


def _source_entries(root: Path) -> list[tuple[str, bytes]]:
    entries: list[tuple[str, bytes]] = []
    for path in sorted(root.rglob("*")):
        relative = path.relative_to(root)
        if path.is_symlink():
            raise PackageError(
                "symlink_not_packaged",
                f"发布 bundle 不接受 symlink: {relative.as_posix()}",
            )
        if any(part in EXCLUDED_DIRS for part in relative.parts):
            continue
        if path.name in EXCLUDED_FILES or path.suffix == ".pyc":
            continue
        if path.is_dir():
            continue
        if not path.is_file():
            raise PackageError(
                "unsupported_source_entry",
                f"发布 bundle 只接受普通文件: {relative.as_posix()}",
            )
        try:
            entries.append((relative.as_posix(), path.read_bytes()))
        except OSError as exc:
            raise PackageError(
                "source_read_failed",
                f"无法冻结 Source 文件: {relative.as_posix()}: {exc}",
            ) from exc
    return entries


def _bundle_bytes(
    entries: Sequence[tuple[str, bytes]],
) -> tuple[bytes, list[dict[str, object]]]:
    output = BytesIO()
    inventory: list[dict[str, object]] = []
    with zipfile.ZipFile(output, "w") as archive:
        for relative, data in entries:
            info = zipfile.ZipInfo(relative, date_time=ZIP_TIMESTAMP)
            info.compress_type = zipfile.ZIP_STORED
            info.create_system = 3
            mode = (
                0o100755
                if relative.startswith("scripts/") and data.startswith(b"#!")
                else 0o100644
            )
            info.external_attr = mode << 16
            info.flag_bits |= 0x800
            archive.writestr(info, data, compress_type=zipfile.ZIP_STORED)
            inventory.append(
                {"path": relative, "sha256": _sha256(data), "size_bytes": len(data)}
            )
    return output.getvalue(), inventory


def _entry_fields(entries: Sequence[tuple[str, bytes]]) -> tuple[str, str]:
    try:
        raw = dict(entries)["SKILL.md"]
        text = raw.decode("utf-8")
    except (KeyError, UnicodeDecodeError) as exc:
        raise PackageError("invalid_source", "SKILL.md 无法读取") from exc
    parsed = validate_skill._frontmatter(text)
    if parsed is None:
        raise PackageError("invalid_source", "SKILL.md frontmatter 无法读取")
    fields, _ = parsed
    return fields["name"], fields["description"]


def _validate_snapshot(
    skill_name: str,
    entries: Sequence[tuple[str, bytes]],
    *,
    required_profile: str,
    capabilities: Sequence[str],
) -> dict[str, object]:
    """Validate only the frozen files that will enter the bundle."""

    with tempfile.TemporaryDirectory(prefix="portable-skill-release-") as directory:
        staged = Path(directory) / skill_name
        staged.mkdir()
        for relative, data in entries:
            target = staged / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(data)
        return validate_skill.validate(
            staged,
            required_profile=required_profile,
            capabilities=capabilities,
        )


def _preflight_immutable(target: Path, expected: bytes) -> bool:
    """Return True when a target must be created, refusing any different content."""

    if target.is_symlink():
        raise PackageError("release_target_conflict", f"目标不能是 symlink: {target}")
    if not target.exists():
        return True
    if not target.is_file():
        raise PackageError("release_target_conflict", f"目标不是已有普通文件: {target}")
    if target.read_bytes() != expected:
        raise PackageError(
            "immutable_release_conflict",
            f"同一 name/version 的已有产物内容不同，拒绝覆盖: {target}",
        )
    return False


def _atomic_write(target: Path, content: bytes) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    file_descriptor, temporary_name = tempfile.mkstemp(
        prefix=f".{target.name}.", suffix=".tmp", dir=target.parent
    )
    temporary = Path(temporary_name)
    try:
        with os.fdopen(file_descriptor, "wb") as handle:
            handle.write(content)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, target)
    finally:
        if temporary.exists():
            temporary.unlink()


def package_release(
    skill_dir: Path,
    output_dir: Path,
    *,
    publisher: str,
    version: str,
    license_name: str,
    repository: str | None = None,
    tags: Sequence[str] = (),
    capabilities: Sequence[str] = (),
    required_profile: str = "compatible",
) -> dict[str, object]:
    requested_root = skill_dir.expanduser().absolute()
    if requested_root.is_symlink():
        raise PackageError(
            "source_symlink", "skill-dir 必须是实际 Source 目录，不能是投影 symlink"
        )
    root = requested_root.resolve()
    if root.name.startswith("sn-"):
        raise PackageError("internal_skill", "sn-* 是内部 Skill，不能作为公开 release 打包")
    destination = output_dir.resolve()
    if destination == root or destination.is_relative_to(root):
        raise PackageError(
            "invalid_output_dir", "output-dir 必须位于 Skill Source 之外"
        )

    publisher = _clean_required("publisher", publisher)
    version = _clean_required("version", version)
    license_name = _clean_required("license", license_name)
    if not VALID_VERSION_RE.fullmatch(version):
        raise PackageError(
            "invalid_version",
            "version 必须以字母或数字开头，且只包含字母、数字、点、下划线、加号或连字符",
        )
    normalized_tags = sorted({_clean_required("tag", tag) for tag in tags})
    normalized_repository = (
        repository.strip() if repository and repository.strip() else None
    )

    if not root.is_dir() or root.is_symlink():
        validation = validate_skill.validate(
            root,
            required_profile=required_profile,
            capabilities=capabilities,
        )
        raise PackageError(
            "validation_failed",
            f"Skill 未达到请求的 {required_profile} profile",
            validation=validation,
        )

    entries = _source_entries(root)
    validation = _validate_snapshot(
        root.name,
        entries,
        required_profile=required_profile,
        capabilities=capabilities,
    )
    if validation["status"] != "pass":
        raise PackageError(
            "validation_failed",
            f"Skill 未达到请求的 {required_profile} profile",
            validation=validation,
        )

    name, description = _entry_fields(entries)
    bundle, inventory = _bundle_bytes(entries)
    bundle_name = f"{name}-{version}.zip"
    metadata_name = f"{name}-{version}.release.json"
    release = {
        "schema_version": 1,
        "contract": CONTRACT,
        "skill": {"name": name, "description": description},
        "release": {
            "publisher": publisher,
            "version": version,
            "license": license_name,
            "repository": normalized_repository,
            "tags": normalized_tags,
            "capabilities": validation["capabilities"],
        },
        "artifact": {
            "file": bundle_name,
            "sha256": _sha256(bundle),
            "size_bytes": len(bundle),
            "files": inventory,
        },
        "validation": validation,
    }
    metadata = (
        json.dumps(release, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
    ).encode("utf-8")
    bundle_path = destination / bundle_name
    metadata_path = destination / metadata_name

    # Preflight the complete pair before either write so a conflict cannot create a partial release.
    create_bundle = _preflight_immutable(bundle_path, bundle)
    create_metadata = _preflight_immutable(metadata_path, metadata)
    if create_bundle:
        _atomic_write(bundle_path, bundle)
    if create_metadata:
        _atomic_write(metadata_path, metadata)

    changed = [
        name
        for name, create in (("bundle", create_bundle), ("metadata", create_metadata))
        if create
    ]
    return {
        "schema_version": 1,
        "contract": RESULT_CONTRACT,
        "status": "pass",
        "changed": changed,
        "bundle": {
            "path": str(bundle_path),
            "sha256": _sha256(bundle),
            "size_bytes": len(bundle),
        },
        "metadata": {
            "path": str(metadata_path),
            "sha256": _sha256(metadata),
            "size_bytes": len(metadata),
        },
        "validation": validation,
    }


def _error_result(error: PackageError) -> dict[str, object]:
    result: dict[str, object] = {
        "schema_version": 1,
        "contract": RESULT_CONTRACT,
        "status": "fail",
        "code": error.code,
        "message": str(error),
    }
    if error.validation is not None:
        result["validation"] = error.validation
    return result


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--skill-dir", type=Path, required=True)
    parser.add_argument("--output-dir", type=Path, required=True)
    parser.add_argument("--publisher", required=True)
    parser.add_argument("--version", required=True)
    parser.add_argument("--license", dest="license_name", required=True)
    parser.add_argument("--repository")
    parser.add_argument("--tag", action="append", default=[])
    parser.add_argument("--capability", action="append", default=[])
    parser.add_argument(
        "--require-profile", choices=validate_skill.PROFILES, default="compatible"
    )
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)
    from apps.agent.stage_entry import resolve_entry
    resolve_entry("sn-create-skill", "package")
    try:
        result = package_release(
            args.skill_dir,
            args.output_dir,
            publisher=args.publisher,
            version=args.version,
            license_name=args.license_name,
            repository=args.repository,
            tags=args.tag,
            capabilities=args.capability,
            required_profile=args.require_profile,
        )
    except PackageError as error:
        result = _error_result(error)
        if args.json:
            print(json.dumps(result, ensure_ascii=False, indent=2, sort_keys=True))
        else:
            print(f"fail [{error.code}]: {error}", file=sys.stderr)
        return 1
    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2, sort_keys=True))
    else:
        print(f"pass: {result['bundle']['path']}")
        print(f"metadata: {result['metadata']['path']}")
        print("changed: " + (", ".join(result["changed"]) or "none"))
    return 0


if __name__ == "__main__":
    sys.exit(main())
