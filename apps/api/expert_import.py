import argparse
import json
import sys
from pathlib import Path

from apps.api.expert_history import TASK, history_root, migrate
from apps.api.expert_store import ExpertError, active_project, transaction
from apps.api.projects import resolve_project
from apps.api.expert_workspaces import register


def main():
    parser = argparse.ArgumentParser(description="将本机可信的偃师 Workspace 登记到 Python 工作台，可同时导入离线任务")
    parser.add_argument("--workspace", type=Path, required=True)
    parser.add_argument("--project", default="global", help="已登记项目的标识")
    parser.add_argument("--name", help="Workspace 在 API 中的标识，默认使用专家名或目录名")
    parser.add_argument("--history-root", type=Path, help="原 Workspace，或带 workspace.json 归属的私有分区或归档")
    parser.add_argument("--task", action="append", help="只导入指定的 Task，可重复使用")
    args = parser.parse_args()
    token = None
    try:
        token = active_project.set(resolve_project(args.project).id)
        with transaction(write=True) as db:
            release = register(db, args.workspace, args.name)
            imported = []
            if args.history_root or args.task:
                root = history_root(release, args.history_root)
                tasks = args.task or sorted(p.name for p in (root / "tasks").iterdir() if p.is_dir() and TASK.fullmatch(p.name))
                for task_id in tasks:
                    t = migrate(db, release, root, task_id)
                    imported.append({"taskId": t["taskId"], "runId": t["runId"], "status": t["status"]})
        print(json.dumps({"workspace": release["id"], "tasks": imported}, ensure_ascii=False))
    except (ExpertError, OSError, ValueError, KeyError, TypeError) as exc:
        print(str(exc) if isinstance(exc, ExpertError) else "无法读取或解析本机 Workspace / 历史记录：" + type(exc).__name__, file=sys.stderr)
        return 1
    finally:
        if token is not None:
            active_project.reset(token)
    return 0


if __name__ == "__main__":
    sys.exit(main())
