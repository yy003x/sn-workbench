import io
import asyncio
import json
import os
import stat
import subprocess
import shutil
import sys
import tempfile
import threading
import time
import unittest
import zipfile
from pathlib import Path

import yaml
from fastapi.testclient import TestClient

from apps.api import expert_agent, expert_commands, expert_models, expert_projects, expert_tasks, expert_tools, workbench_service
from apps.api.expert_files import prepare_business_file, shared_business_file
from apps.api.expert_runners import pi_sandbox, runner_env
from apps.api.expert_store import ExpertError, add_item, digest, get, now, put, run_directory, transaction
from apps.api.expert_worker import accept
from apps.api.expert_workspaces import register, resource, skill_scripts
from apps.api.main import app
from apps.workspace import project_scope


class ExpertWorkbenchTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        for key, val in (("SN_EXPERT_DATA_DIR", self.root / "state"), ("SN_EXPERT_PUBLISH_ROOTS", self.root / "share")):
            old = os.environ.get(key)
            self.addCleanup(self.restore, key, old)
            os.environ[key] = str(val)
        self.http = self.enterContext(TestClient(app, base_url="http://127.0.0.1", client=("127.0.0.1", 4300)))

    @staticmethod
    def restore(key, old):
        if old is None:
            os.environ.pop(key, None)
        else:
            os.environ[key] = old

    def call(self, route, body=None, status=200):
        response = self.http.post("/api/" + route, json=body or {})
        self.assertEqual(response.status_code, status, response.text[:300])
        return response.json()

    def make_release(self, prefix=""):
        session = self.call(prefix + "agent/create", {"profile": "orchestrator", "workspace": None})["id"]
        step = {"id": "write", "skill": "general", "instruction": "写入摘要", "output": "摘要文件"}
        design = {"title": "本地摘要", "stages": [{"id": "review", "runner": "pi", "steps": [step]}]}
        self.call(prefix + "agent/draft-edit", {"id": session, "revision": None, "design": design})
        self.call(prefix + "designer/publish", {"id": session, "revision": 2}, 409)
        release = self.call(prefix + "designer/publish", {"id": session, "revision": 1})["release"]
        return session, release, design

    def test_drain_and_read_only_preserve_existing_records(self):
        mode = "SN_WORKBENCH_RUNTIME_MODE"
        self.addCleanup(self.restore, mode, os.environ.get(mode))
        os.environ[mode] = "active"
        session, release, design = self.make_release()
        original = {"id": session, "requestId": "first", "message": "本地回执"}
        with transaction(write=True) as db:
            put(db, "config", "model", {"baseUrl": "https://example.invalid", "model": "offline"})
            receipt, _ = expert_agent.command(db, "send", original)
        os.environ[mode] = "drain"
        self.assertEqual(self.call("agent/send", original), receipt)
        self.assertIn("请求 ID", self.call("agent/send", {**original, "message": "另一条"}, 409)["error"]["message"])
        new = {**original, "requestId": "second"}
        self.assertEqual(self.call("agent/send", new, 409)["error"]["code"], "INTAKE_CLOSED")
        response = self.call(f"workspaces/{release}/invoke", {"operation": "report"}, 409)
        self.assertEqual(response["error"]["code"], "INTAKE_CLOSED")
        with self.assertRaises(ExpertError) as denied_call:
            asyncio.run(expert_agent.outside_tool(("workspace_invoke", release, {"operation": "report"}, {}, None, None)))
        self.assertEqual(denied_call.exception.code, "INTAKE_CLOSED")
        refused = self.call("workspaces/" + release + "/start", {"input": "排空期间的新任务"}, 409)
        self.assertEqual(refused["error"]["code"], "INTAKE_CLOSED")
        with transaction(write=True) as db:
            put(db, "migration-test", "in-flight", {"status": "stopped"})
        os.environ[mode] = "read-only"
        self.assertEqual(self.call("agent/send", original), receipt)
        self.assertEqual(self.call("agent/send", new, 409)["error"]["code"], "INTAKE_CLOSED")
        history = self.call("agent/session", {"id": session})
        self.assertEqual(history["artifacts"]["draft"]["value"]["design"], design)
        with transaction() as db:
            self.assertEqual(get(db, "migration-test", "in-flight")["status"], "stopped")
        with self.assertRaises(ExpertError) as denied:
            with transaction(write=True):
                self.fail("只读服务不应打开写事务")
        self.assertEqual(denied.exception.code, "READ_ONLY")

    def test_migration_checks_retired_project_before_service_replacement(self):
        directory = self.root / "state/projects/retired"
        with transaction(root=directory, write=True) as db:
            put(db, "task", "workflow/session", {"runId": "old-run", "status": "running", "transport": "acp"})
        with self.assertRaisesRegex(ExpertError, "retired.*workflow/session"):
            expert_projects.check_migration({**os.environ, "SN_WORKBENCH_RUNTIME_MODE": "drain"})
        with transaction(root=directory, write=True) as db:
            put(db, "task", "workflow/session", {"runId": "old-run", "status": "stopped", "transport": "acp"})
        expert_projects.check_migration()
        self.assertFalse((directory.parent.parent / "workbench.sqlite3").exists())

    def test_release_is_frozen_and_exportable(self):
        session, release, design = self.make_release()
        self.assertEqual(self.call("designer/load", {"release": release})["draft"], design)
        self.assertEqual(self.call("services")["services"][0]["name"], release)
        saved = self.call("agent/draft-save", {"id": session, "revision": 2})
        reopened = self.call("agent/create", {"from": {"savedId": saved["id"]}})
        actual = self.call("agent/session", {"id": reopened["id"]})
        self.assertEqual(actual["artifacts"]["draft"]["value"]["design"], design)
        response = self.http.get("/api/expert-releases/" + release + "/workspace.zip")
        self.assertEqual(response.status_code, 200)
        with zipfile.ZipFile(io.BytesIO(response.content)) as archive:
            self.assertIn("skills/general/SKILL.md", archive.namelist())
            self.assertEqual(yaml.safe_load(archive.read("workflow.yaml"))["stages"][0]["agent"], "agents/pi.md")

    def test_project_assets_and_controls_have_distinct_owners(self):
        source = self.root / "source"
        self.addCleanup(self.restore, "SN_WORKBENCH_PROJECT_SOURCE", os.environ.get("SN_WORKBENCH_PROJECT_SOURCE"))
        os.environ["SN_WORKBENCH_PROJECT_SOURCE"] = str(source)
        configs = source / "configs" / "projects"
        configs.mkdir(parents=True)
        for project in ("books", "notes"):
            (configs / (project + ".yaml")).write_text(f"title: {project}\ndomain: 本机验收\n")
            docs = source / project / "documents"
            docs.mkdir(parents=True)
            (docs / "说明.txt").write_text(project)
        docs = source / "books" / "documents"
        skill = source / "books/skills/review"
        skill.mkdir(parents=True)
        (skill / "SKILL.md").write_text("验收项目的审阅说明")
        (source / "skills").mkdir()
        index = {"skills": [{"name": "review", "scope": "project", "project": "books", "source": "books/skills/review",
                             "category": "books", "short_description": "审阅文稿", "enabled": True}]}
        archived = skill.parent / "old-review"
        archived.mkdir()
        (archived / "SKILL.md").write_text("原有审阅流程")
        index["skills"].append({**index["skills"][0], "name": "old-review", "source": "books/skills/old-review",
                                "short_description": "原有审阅流程", "host_retired": True, "projection": None})
        (source / "skills/index.json").write_text(json.dumps(index))
        (docs / "link.txt").symlink_to(source / "notes/documents/说明.txt")
        (docs / ".private").write_text("hidden")
        self.assertNotIn("books", {p["id"] for p in self.call("studio/projects")["items"]})
        self.call("p/books/studio/starter", {}, 404)
        # 显式登记的测试项目继续覆盖隔离和历史读取，外仓发现不能赋予同等权限。
        self.addCleanup(setattr, project_scope, "ROOT", project_scope.ROOT)
        self.addCleanup(setattr, project_scope, "PROJECTS_CONFIG", project_scope.PROJECTS_CONFIG)
        project_scope.ROOT, project_scope.PROJECTS_CONFIG = source, configs
        (configs / "global.yaml").write_text("title: 司南\ndomain: workbench\n")
        self.assertIn("books", {p["id"] for p in self.call("studio/projects")["items"]})
        self.assertEqual(self.call("p/books/studio/assets", {"group": "skills", "search": "文稿"})["items"][0]["name"], "review")
        self.assertIn("review", self.call("p/books/designer/info")["skills"])
        legacy = self.http.get("/api/skills/internal/skills", params={"project": "books"}).json()
        surfaces = {s["name"]: s["surface"] for s in legacy["skills"] if s.get("project") == "books"}
        self.assertEqual(surfaces, {"review": "specialist", "old-review": "retired"})
        for owner in ("books", "notes"):
            path = f"p/{owner}/studio/"
            files = self.call(path + "assets", {"group": "documents"})
            self.assertEqual([r["ref"] for r in files["items"]], ["说明.txt"])
            item = self.call(path + "preview", {"group": "documents", "ref": "说明.txt"})
            self.assertEqual(item["text"], owner)
            self.assertEqual(self.http.get(item["url"]).text, owner)
        self.call("p/books/studio/preview", {"group": "documents", "ref": "link.txt"}, 404)
        self.assertEqual(self.http.get("/api/p/books/studio-files/documents/.private").status_code, 403)
        self.call("p/no-project/studio/tasks", {}, 404)

        self.call("p/books/studio/starter", {}, 404)
        _, release, _ = self.make_release("p/books/")
        session = self.call("p/books/agent/create", {"workspace": release})["id"]
        self.call("p/books/task-panel/" + release + "/start", {"input": "未确认"}, 403)
        for prefix in ("", "p/notes/"):
            self.assertEqual(self.call(prefix + "agent/sessions")["sessions"], [])
            self.call(prefix + "agent/session", {"id": session}, 404)
            self.call(prefix + "designer/load", {"release": release}, 404)
        self.call("p/books/designer/settings", {"addModel": "studio-local"})
        self.assertIn("studio-local", self.call("p/notes/designer/info")["modelCandidates"])
        # 独立归档只有 books 的数据库。共享模型缺失时，两种历史页面仍能加载。
        archive = self.root / "archive"
        books = archive / "projects/books"
        books.mkdir(parents=True)
        shutil.copyfile(self.root / "state/projects/books/workbench.sqlite3", books / "workbench.sqlite3")
        (books.parent / "notes").symlink_to(books, target_is_directory=True)
        os.environ["SN_EXPERT_DATA_DIR"] = str(archive)
        self.addCleanup(self.restore, "SN_WORKBENCH_RUNTIME_MODE", os.environ.get("SN_WORKBENCH_RUNTIME_MODE"))
        os.environ["SN_WORKBENCH_RUNTIME_MODE"] = "read-only"
        self.assertIn(release, self.call("p/books/designer/info")["releases"])
        self.assertIn("model", self.call("p/books/agent/info"))
        self.assertEqual(self.call("p/books/agent/session", {"id": session})["session"]["id"], session)
        self.assertFalse((archive / "workbench.sqlite3").exists())
        self.call("p/notes/agent/sessions", {}, 403)

    def test_confirm_replay_and_host_stop(self):
        _, release, _ = self.make_release()
        ticket = self.call("designer/prepare", {"op": "start", "workspace": release, "input": "验收", "source": "button"})
        target = {"ticket": ticket["ticket"], "workspace": release, "taskId": None}
        # 同一事务先受理再登记停止意图，新宿主读到后真实退出，全程无需模型服务。
        with transaction(write=True) as db:
            reply = expert_tasks.confirm(db, target)
            task_id = reply["receipt"]["taskId"]
            expert_tasks.manage(db, release, "stop")
            stop = expert_tasks.prepare(db, {"workspace": release, "taskId": task_id, "op": "stop"})
            self.assertEqual(expert_tasks.confirm(db, {k: stop[k] for k in ("ticket", "workspace", "taskId")})["outcome"], "accepted")
            self.assertFalse(expert_tasks.manage(db, release, "status")["running"])
        self.assertEqual(self.call("designer/confirm", target), reply)
        deadline = time.monotonic() + 15
        while True:
            view = self.call("task-panel/" + release + "/status", {"taskId": task_id})["task"]
            if view["status"] == "stopped" or time.monotonic() >= deadline:
                break
            time.sleep(0.05)
        self.assertEqual(view["status"], "stopped", view)
        page = self.call("workspaces/" + release + "/list", {"statusFilter": "stopped"})
        self.assertTrue(page["complete"])
        self.assertEqual([t["taskId"] for t in page["tasks"]], [task_id])
        self.call("task-panel/" + release + "/continue", {"taskId": task_id}, 403)

    def test_publish_copies_source_and_attachments(self):
        share = self.root / "share"
        share.mkdir()
        (share / "note.md").write_text("# 交接\n\n[附件](attachment.txt)\n<script>broken()</script>")
        (share / "attachment.txt").write_text("已交付")
        published = self.http.post("http://127.0.0.1:8765/api/publish", json={"path": str(share / "note.md")})
        self.assertEqual(published.status_code, 200, published.text)
        reply = published.json()
        port = os.environ.get("AGENT_WORKBENCH_WEB_PORT", "5678")
        self.assertTrue(reply["url"].startswith(f"http://127.0.0.1:{port}/published?id="))
        self.assertTrue(reply["downloadUrl"].startswith("http://127.0.0.1:8765/api/expert-files/"))
        self.assertEqual(self.http.get(reply["downloadUrl"]).content, (share / "note.md").read_bytes())
        (share / "attachment.txt").unlink()
        record = self.call("designer/publication", {"id": reply["id"]})
        self.assertNotIn("<script>", record["html"])
        part = record["html"].split('href="')[1].split('"')[0]
        self.assertEqual(self.http.get(part).content.decode(), "已交付")
        forbidden = self.http.post("/api/services", json={}, headers={"origin": "https://elsewhere.example"})
        self.assertEqual(forbidden.status_code, 403)

    def test_declared_business_files_and_scoped_receipt(self):
        source = self.root / "source"
        source.mkdir()
        (source / "materials").mkdir()
        (source / "materials" / "brief.txt").write_text("业务输入")
        attempt = self.root / "task" / "attempt"
        attempt.mkdir(parents=True)
        working = attempt.parent / "work"
        local = prepare_business_file(source, working, Path("materials"), True, "one")
        self.assertEqual((local / "brief.txt").read_text(), "业务输入")
        for write in (False, True, False):
            path = prepare_business_file(source, working, Path("materials/brief.txt"), write, "one")
            self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600 if write else 0o400)
        prepare_business_file(source, working, Path("materials"), True, "one", scopes=[("materials", True), ("materials/brief.txt", False)])
        self.assertEqual(stat.S_IMODE((local / "brief.txt").stat().st_mode), 0o400)
        (local / "answer.txt").write_text("已交付")
        request = {"taskId": "one", "businessScopes": [["materials", True], ["materials/brief.txt", False]]}
        def submit(path):
            return accept(json.dumps({"status": "succeeded", "summary": "收件", "artifacts": [str(path)]}), attempt, request=request)
        self.assertEqual(submit(local / "answer.txt")[1], [("materials/answer.txt", "已交付".encode())])
        with self.assertRaises(ExpertError):
            submit(local / "brief.txt")
        with self.assertRaises(ExpertError):
            submit(source / "materials" / "brief.txt")
        self.assertFalse((source / "materials" / "answer.txt").exists())
        release = {"sourceRoot": str(source), "resourceRefs": ["skills/team/SKILL.md"]}
        shared = shared_business_file(release, Path("materials"), True)
        request["sharedBusinessRoot"] = str(source)
        (shared / "result.txt").write_text("共享交付")
        for ref in (shared / "result.txt", "materials/result.txt"):
            self.assertEqual(submit(ref)[1], [("materials/result.txt", "共享交付".encode())])
        with self.assertRaises(ExpertError):
            submit(shared / "brief.txt")
        with self.assertRaises(ExpertError):
            shared_business_file(release, Path("skills/team"), True)
        for ref in ("materials/auth.json", "nested/Tasks/original.json", "materials/service.key"):
            with self.subTest(ref=ref), self.assertRaises(ExpertError):
                resource(source, ref)

    def test_streamed_tool_arguments_and_missing_terminal(self):
        async def frames(items):
            for item in items:
                yield "data: " + json.dumps(item)
                yield ""
        def chat(delta, finish=None):
            return {"choices": [{"index": 0, "delta": delta, "finish_reason": finish}]}
        records = [chat({"content":"正在查询"}), chat({"tool_calls":[{"index":0, "id":"call",
                   "function":{"name":"workspace_info", "arguments":"{"}}]}),
                   chat({"tool_calls":[{"index":0,"function":{"arguments":"}"}}]}, "tool_calls")]
        observed = []
        body = asyncio.run(expert_models.stream_body("openai-chat", frames(records), observed.append))
        self.assertEqual(observed, ["正在查询"])
        self.assertEqual(json.loads(body["choices"][0]["message"]["tool_calls"][0]["function"]["arguments"]), {})
        with self.assertRaises(ExpertError):
            asyncio.run(expert_models.stream_body("openai-chat", frames(records[:-1]), None))
        anthropic = [{"type":"content_block_start","index":0,"content_block":{"type":"text","text":""}},
                     {"type":"content_block_delta","index":0,"delta":{"type":"text_delta","text":"已查询"}},
                     {"type":"message_delta","delta":{"stop_reason":"end_turn"}},{"type":"message_stop"}]
        body = asyncio.run(expert_models.stream_body("anthropic", frames(anthropic), None))
        self.assertEqual(body["content"], [{"type":"text","text":"已查询"}])
        done = {"status":"completed", "output":[{"type":"message","content":[{"type":"output_text","text":"完成"}]}]}
        body = asyncio.run(expert_models.stream_body("openai-responses", frames([{"type":"response.completed","response":done}]), None))
        self.assertEqual(body, done)

    def test_registered_file_tools_filter_descendants_and_page_utf8(self):
        session_id, release, _ = self.make_release()
        source = self.root / "workspace"
        exported = self.http.get("/api/expert-releases/" + release + "/workspace.zip")
        with zipfile.ZipFile(io.BytesIO(exported.content)) as archive:
            archive.extractall(source)
        directory = source / "materials"
        directory.mkdir()
        brief = directory / "brief.txt"
        brief.write_text("甲乙\n查询13")
        denied = directory / "other.txt"
        denied.write_text("查询14")
        (directory / "auth.json").write_text("查询15")
        (directory / "linked.txt").symlink_to(brief)
        with transaction(write=True) as db:
            register(db, source, "file-example")
            session = get(db, "session", session_id)
            cfg = expert_tools.settings(db)
            expert_tools.settings(db, {**cfg, "permissions": {**cfg["permissions"], "deny": [f"file_read({denied})"]}})
            def run(name, **args):
                call = {"name": name, "args": args}
                target, _, _ = expert_tools.context(db, session, call)
                return expert_tools.invoke(db, session, call, target)
            self.assertIn(str(source), run("file_roots")["roots"])
            self.assertEqual(run("file_list", path=str(directory))["entries"], [{"path": str(brief), "type": "file"}])
            self.assertEqual(run("file_search", path=str(source), query=r"查询\d+", regex=True)["matches"],
                             [{"path": str(brief), "text": "查询13", "line": 2}])
            page = run("file_read", path=str(brief), maxBytes=4)
            self.assertEqual((page["text"], page["nextOffset"]), ("甲", 3))
            self.assertEqual(run("file_read", path=str(brief), offset=page["nextOffset"])["text"], "乙\n查询13")
            with self.assertRaises(ExpertError):
                run("file_search", path=str(denied), query="查询")
            with self.assertRaises(ExpertError):
                run("file_read", path=str(directory / "linked.txt"))

    def test_control_model_reference_stays_out_of_worker_environment(self):
        var = "SN_CHECK_PRIVATE_KEY"
        self.addCleanup(self.restore, var, os.environ.get(var))
        os.environ[var] = "本地测试值"
        settings = self.call("designer/settings", {"apiKey": "${SN_CHECK_PRIVATE_KEY}"})
        self.assertEqual(settings["keyReference"], var)
        self.assertNotIn("本地测试值", json.dumps(settings, ensure_ascii=False))
        with transaction() as db:
            self.assertNotIn(var, runner_env(db))

    def test_plain_key_is_rejected_and_legacy_settings_migrate(self):
        self.addCleanup(self.restore, "XDG_CONFIG_HOME", os.environ.get("XDG_CONFIG_HOME"))
        os.environ["XDG_CONFIG_HOME"] = str(self.root / "config")
        old = "local-migration-test-value"
        self.call("designer/settings", {"apiKey": old}, 400)
        with transaction(write=True) as db:
            put(db, "config", "model", {"apiKey": old})
        with TestClient(app), transaction() as db:
            saved = get(db, "config", "model")
            self.assertEqual(saved["apiKey"], "${SN_EXPERT_MODEL_API_KEY}")
            config = expert_models.connection(db)
            self.assertEqual(config["apiKey"], old)
            self.assertNotIn(old, str(expert_models.public(config)))
        self.assertNotIn(old.encode(), (self.root / "state/workbench.sqlite3").read_bytes())
        self.assertEqual(stat.S_IMODE(expert_models._private_env().stat().st_mode), 0o600)

    def test_start_free_text_and_declared_parameters(self):
        release = {"expert": {"commands": {"start": {"parameters": {"format": {"type": "string"}}}}}}
        prose = "Summarize the author's report\n  Keep this line and its indentation."
        with transaction() as db:
            parse = lambda raw, params=None: expert_commands.start_input(db, release, raw, params)[1:]
            self.assertEqual(parse(prose), (prose, {}))
            self.assertEqual(parse('--format "short summary"\n' + prose), (prose, {"format": "short summary"}))
            self.assertEqual(parse(prose, {"format": "brief"}), (prose, {"format": "brief"}))
            self.assertEqual(parse("Explain what --help prints."), ("Explain what --help prints.", {}))

    def test_recovery_checks_the_original_dispatch_and_restarts_in_a_fresh_run(self):
        _, name, _ = self.make_release()
        key, aid = name + "/example", "attempt-one"
        with transaction(write=True) as db:
            release = get(db, "release", name)
            task = {"key": key, "taskId": "example", "runId": "first", "workspace": name, "status": "stopped", "input": "本地验收",
                    "owner": "previous", "writerEpoch": 1, "stages": expert_tasks.new_stages(release), "commandInput": {"command": "start", "parameters": {}},
                    "events": [], "results": [], "createdAt": now(), "updatedAt": now()}
            put(db, "task-definition", key, release)
            attempt = {"attemptId": aid, "status": "stopped", "requestSha256": digest({})}
            task["stages"][0]["steps"][0].update(status="stopped", branches=[{"status": "stopped", "attempts": [attempt]}])
            put(db, "task", key, task)
            put(db, "business-command", aid, {"status": "completed", "callId": "first-dispatch", "requestSha256": digest({})})
            old_file = run_directory(task) / "work/old-result"
            old_file.parent.mkdir(parents=True)
            old_file.write_text("上一轮交付")
        receipt = asyncio.run(expert_tasks.repair_workspace(name, {"taskId": "example"}))
        self.assertEqual(receipt["unconfirmedAttempts"], [aid])
        self.assertNotIn("resumed", receipt)
        with transaction(write=True) as db:
            self.assertEqual(get(db, "task", key)["writerEpoch"], 1)
            self.assertEqual(get(db, "business-command", aid)["callId"], "first-dispatch")
            expert_tasks.workspace_op(db, name, "restart", {"taskId": "example"})
            fresh = get(db, "task", key)
            self.assertNotEqual(fresh["runId"], "first")
            self.assertFalse((run_directory(fresh) / "work/old-result").exists())
            self.assertEqual((run_directory(get(db, "past-run", "first")) / "work/old-result").read_text(), "上一轮交付")
            expert_tasks.manage(db, name, "stop")
            expert_tasks.workspace_op(db, name, "stop", {"taskId": "example"})
            self.assertFalse(expert_tasks.manage(db, name, "status")["running"])
        self.wait_for_worker(name, "example")
        with transaction(write=True) as db:
            expert_tasks.manage(db, name, "start")
            expert_tasks.workspace_op(db, name, "continue", {"taskId": "example"})
            self.assertEqual(get(db, "task", key)["commandInput"], {"command": "continue", "parameters": {}})
            expert_tasks.workspace_op(db, name, "stop", {"taskId": "example"})
        self.wait_for_worker(name, "example")

    def wait_for_worker(self, name, task_id):
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            with transaction() as db:
                task = expert_tasks.task_for(db, name, task_id)
            if not expert_tasks.group_alive(task.get("pid")):
                self.assertEqual(task["status"], "stopped")
                return
            time.sleep(0.04)
        self.fail("临时任务未按停止请求结束")

    def test_stale_confirmation_cannot_target_another_task_run_or_release(self):
        sid, name, _ = self.make_release()
        with transaction(write=True) as db:
            session = get(db, "session", sid)
            session.update(workspace=name, selectedTaskId="source")
            source = {"taskId": "source", "workspace": name, "runId": "run-1", "owner": "owner", "status": "succeeded"}
            put(db, "task", name + "/source", source)
            put(db, "task", name + "/other", source | {"taskId": "other"})
            args = {"workspace": name, "action": "export", "sourceTaskId": "source", "parameters": {}}
            with self.assertRaises(ExpertError):
                expert_tools.context(db, session, {"name": "workspace_action", "args": args | {"sourceTaskId": "other"}})
            for tool, values in [("workspace_action", args), ("workspace_start", {"workspace": name, "input": "测试"})]:
                item = add_item(session, "tool", name=tool)
                call = {"id": item["id"], "itemId": item["id"], "name": tool, "args": values}
                session["queue"] = [call]
                expert_agent.advance_tool(db, session)
                self.assertEqual(item["status"], "waiting")
                if tool == "workspace_action":
                    put(db, "task", name + "/source", source | {"runId": "run-2"})
                else:
                    put(db, "release", name, get(db, "release", name) | {"version": 2})
                call["permitted"] = True
                expert_agent.advance_tool(db, session)
                self.assertEqual(item["status"], "error")
                self.assertIn("已变化", item["result"])

    def test_terminal_scripts_are_scoped_to_the_frozen_skill(self):
        steps = [{"skill": f"skills/{skill}/SKILL.md"} for skill in ("sort", "sort/publish", "notify")]
        scripts = {f"skills/{skill}/scripts/run.sh": skill for skill in ("sort", "sort/publish", "notify")}
        release = {"design": {"stages": [{"steps": steps}]}, "businessScripts": scripts}
        for step in steps:
            script = str(Path(step["skill"]).parent / "scripts/run.sh")
            self.assertEqual(skill_scripts(release, step["skill"]), {script: scripts[script]})

    def test_pi_file_boundary_applies_to_shell_children(self):
        attempt, shared = self.root / "attempt", self.root / "shared"
        attempt.mkdir()
        shared.mkdir()
        brief = shared / "brief.txt"
        brief.write_text("保留")
        if sys.platform != "darwin" and not shutil.which("bwrap"):
            with self.assertRaisesRegex(ExpertError, "bubblewrap"):
                pi_sandbox(attempt, [shared], [brief])
            return
        prefix = pi_sandbox(attempt, [shared], [brief])
        subprocess.run([*prefix, "/bin/sh", "-c", 'echo ok > "$1"; echo ok > "$2"', "sh",
                        str(attempt / "result"), str(shared / "allowed")], check=True)
        result = subprocess.run([*prefix, "/bin/sh", "-c", 'echo changed > "$1"', "sh", str(brief)], capture_output=True)
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(brief.read_text(), "保留")

    def test_stop_verifies_group_leader_birth_and_record_status(self):
        with subprocess.Popen(["sleep", "20"], start_new_session=True) as child:
            try:
                birth = workbench_service.process_identity(child.pid)
                self.assertTrue(birth)
                state = {"manager": "workbench_service", "pid": child.pid, "status": "running", "process_identity": birth}
                for stale in (state | {"status": "stopped"}, state | {"process_identity": "older"}):
                    self.assertFalse(workbench_service.stop_pid(stale, 0.2))
                    self.assertIsNone(child.poll())
                    self.assertNotEqual(workbench_service.managed_record(stale)["status"], "running")
                self.assertTrue(workbench_service.stop_pid(state, 0.5))
            finally:
                child.terminate()

    def test_script_cancel_stops_child_process_group(self):
        script = self.root / "run.sh"
        script.write_text('sleep 20 &\nprintf "%s" "$!" > child.pid\nwait\n')
        release = {"sourceRoot": str(self.root), "businessScripts": {"run.sh": digest(script.read_text())}}
        async def cancel():
            stop = threading.Event()
            job = asyncio.create_task(asyncio.to_thread(expert_commands.call_script, release, "sh", "run.sh", None,
                                      argument=self.root, cancel=stop, seconds=3, env={}))
            pid_file = self.root / "child.pid"
            try:
                while not job.done() and not pid_file.exists():
                    await asyncio.sleep(0.02)
            finally:
                stop.set()
            with self.assertRaisesRegex(ExpertError, "未获确认"):
                await job
            pid = int(pid_file.read_text())
            for _ in range(30):
                if not workbench_service.process_alive(pid):
                    return
                await asyncio.sleep(0.02)
            self.fail("取消后脚本的子进程仍在运行")
        asyncio.run(cancel())
