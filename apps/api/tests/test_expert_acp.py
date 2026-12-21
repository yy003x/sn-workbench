import asyncio
import hashlib
import json
import os
import shutil
import socket
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from uuid import uuid4

from acp import schema
from acp.connection import StreamDirection, StreamEvent
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from apps.api import expert_acp_handoff as handoff, expert_acp_state as control
from apps.api.expert_acp_permissions import AdapterClient, text_permission_scope
from apps.api.expert_acp_profile import resolve_pi_model
from apps.api.expert_acp_trust import configure_tls, permits_tls, SSL_POLICY, system_ca_bundle
from apps.api.expert_acp_runner import AcpRunner, executable
from apps.api.expert_acp_sandbox import runtime_paths, sandbox
from apps.api.expert_acp_session import cancel, create, reconcile_session
from apps.api.expert_files import put_file
from apps.api.expert_store import ExpertError, find, get, put, records, transaction
from apps.api.expert_worker import BusinessFailure, accept, business, finish_task
from apps.api.main import app
from apps.api.tests.runtime_fixture import ControlledProvider


class AcpTaskTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        previous = os.environ.get("SN_EXPERT_DATA_DIR")
        os.environ["SN_EXPERT_DATA_DIR"] = str(self.root / "state")
        if previous is None:
            self.addCleanup(os.environ.pop, "SN_EXPERT_DATA_DIR", None)
        else:
            self.addCleanup(os.environ.__setitem__, "SN_EXPERT_DATA_DIR", previous)

    def test_manifest_budget_and_all_names(self):
        rows = [{"stageId": "draft", "stepId": "write", "attemptId": "upstream", "summary": "BODY_MARKER",
                 "files": [{"label": f"part/{i}/same.md", "sha256": "a" * 64, "fileId": str(i)} for i in range(2200)]}]
        prompts = []
        for size in (1024, 5 * 1024 * 1024):
            directory = self.root / str(size) / "attempt"
            directory.mkdir(parents=True)
            req = {"attemptId": "attempt", "input": "BODY_MARKER" + "x" * size, "instruction": "read sources",
                   "output": "result.md", "business": {"parameters": {"long": "BODY_MARKER"}, "files": {}}, "batch": None}
            initial, fingerprint = handoff.prepare(directory, req, {"skills": {"general": "BODY_MARKER"}}, {},
                                                   {"skill": "general"}, rows)
            manifest = (directory / "request.md").read_bytes()
            self.assertLessEqual(len(initial.encode()), handoff.PROMPT_BYTES)
            self.assertNotIn(b"BODY_MARKER", manifest)
            self.assertNotIn("BODY_MARKER", initial)
            self.assertEqual(hashlib.sha256(manifest).hexdigest(), fingerprint)
            paths = [json.loads(line) for line in manifest.decode().splitlines() if line.startswith("{")]
            self.assertEqual([p["name"] for p in paths if "sha256" in p], [f"part/{i}/same.md" for i in range(2200)])
            prompts.append(initial.replace(str(directory.parent), "<run>"))
        self.assertEqual(prompts[0].splitlines()[:2], prompts[1].splitlines()[:2])

    def test_accepted_upstream_bytes_are_only_referenced(self):
        release = {"sourceRoot": str(self.root), "skills": {"general": "Read the upstream file as needed."}}
        spec = {"id": "next", "skill": "general", "operation": "review-draft"}
        for size in (1024, 5 * 1024 * 1024):
            with self.subTest(size=size):
                blob = b"PRIVATE_UPSTREAM_BODY" + b"x" * size
                directory = self.root / str(size) / "attempt"
                directory.mkdir(parents=True)
                with transaction(write=True) as db:
                    key = put_file(db, "result.md", blob)
                    accepted = {"stageId": "first", "stepId": "draft", "attemptId": "source", "artifacts": [],
                                "summary": "PRIVATE_UPSTREAM_BODY", "data": {"raw": "PRIVATE_UPSTREAM_BODY"},
                                "files": [{"fileId": key, "label": "result.md", "sha256": hashlib.sha256(blob).hexdigest()}]}
                    task = {"taskId": "task", "runId": "run", "input": "review", "results": [accepted]}
                    inputs, _, previous = business(db, task, spec, None, directory, release)
                request = {"attemptId": "attempt", "stageId": "audit", "input": "review", "instruction": "Review the previous result",
                           "output": "result.md", "business": inputs, "previous": previous, "batch": None}
                prompt, _ = handoff.prepare(directory, request, release, {}, spec, [accepted])
                manifest = (directory / "request.md").read_text()
                self.assertNotIn("PRIVATE_UPSTREAM_BODY", manifest + prompt)
                self.assertLessEqual(len(prompt.encode()), handoff.PROMPT_BYTES)
                ref = next(json.loads(row) for row in manifest.splitlines() if row.startswith('{"name":"result.md"'))
                self.assertEqual(Path(ref["path"]).read_bytes(), blob)
                paths = {r["name"]: Path(r["path"]) for line in manifest.splitlines() if line.startswith("{") for r in [json.loads(line)]}
                self.assertEqual(paths["任务资料目录"], self.root)
                self.assertEqual(json.loads(paths["step.json"].read_text()), {"stageId": "audit", "stepId": "next", "operation": "review-draft"})

    def test_result_requires_regular_nonempty_file(self):
        with self.assertRaisesRegex(ExpertError, "没有交付"):
            handoff.delivery(self.root)
        dest = self.root / "result.md"
        dest.write_text("---\nbatches: []\n---\naccepted")
        blob, metadata, body = handoff.delivery(self.root)
        self.assertEqual((blob, metadata, body), (dest.read_bytes(), {"batches": []}, "accepted"))
        failed = b"---\r\nstatus: failed\r\nsummary: refused\r\n---\r\nreason\r\n"
        dest.write_bytes(failed)
        blob, metadata, _ = handoff.delivery(self.root)
        self.assertEqual(blob, failed)
        with self.assertRaisesRegex(BusinessFailure, "refused"):
            accept(json.dumps(metadata), self.root)
        dest.write_text("---\nhandoff: for next step\nnotice: {summary: done}\npublic: {summary: brief, artifacts: []}\n---\nbody")
        _, metadata, body = handoff.delivery(self.root)
        accepted, _ = accept(json.dumps({"status": "succeeded", "summary": body, **metadata}), self.root)
        self.assertEqual((accepted["handoff"], accepted["notice"], accepted["declared"]),
                         ("for next step", {"summary": "done"}, {"summary": "brief", "artifacts": []}))
        dest.write_text("---\nsummary: &x [*x]\n---\nrecursive")
        with self.assertRaises(ExpertError):
            handoff.delivery(self.root)
        dest.unlink()
        dest.symlink_to(self.root / "elsewhere")
        with self.assertRaises(OSError):
            handoff.delivery(self.root)

    @unittest.skipUnless(Path("/usr/bin/sandbox-exec").exists() or shutil.which("bwrap") and shutil.which("pasta"), "缺少 ACP 沙箱")
    def test_adapter_only_sees_task_material_and_cannot_connect_to_host(self):
        storage = self.root / "private"
        attempt = storage / "task" / "attempt"
        attempt.mkdir(parents=True)
        other = storage / "other-task"
        other.write_text("private record")
        material = self.root / "project"
        material.mkdir()
        source = material / "input.md"
        source.write_text("accepted input")
        other_project = self.root / "other-project.md"
        other_project.write_text("outside")
        node = shutil.which("node")
        prefix = sandbox(attempt, [], [], material=material, inputs=attempt.parent / "inputs",
                         upstream=attempt.parent / "upstream", private_root=storage, runtime=runtime_paths([node]))
        allowed = subprocess.run([*prefix, "/bin/cat", str(source)], capture_output=True)
        self.assertEqual((allowed.returncode, allowed.stdout), (0, b"accepted input"))
        for path in (other_project, other):
            self.assertNotEqual(subprocess.run([*prefix, "/bin/cat", str(path)], capture_output=True).returncode, 0)
        if node:
            addrs = [(socket.AF_INET, "127.0.0.1")]
            if socket.has_ipv6:
                addrs.append((socket.AF_INET6, "::1"))
            cmd = "const s=require('net').connect(Number(process.argv[1]),process.argv[2]);s.on('connect',()=>process.exit(1));s.on('error',()=>process.exit(0));"
            for family, address in addrs:
                with self.subTest(address=address), socket.create_server((address, 0), family=family) as listener:
                    port = str(listener.getsockname()[1])
                    subprocess.run([*prefix, str(Path(node).resolve()), "-e", cmd, port, address], timeout=8, check=True)

    @unittest.skipUnless(sys.platform == "darwin" and Path("/usr/bin/security").exists(), "仅 macOS 需要导出系统根证书")
    def test_system_ca_bundle_is_exported_to_attempt_private_directory(self):
        with tempfile.TemporaryDirectory() as temp:
            bundle = system_ca_bundle(Path(temp))
            self.assertIsNotNone(bundle)
            data = bundle.read_bytes()
            mode = stat.S_IMODE(bundle.stat().st_mode)
        self.assertIn(b"BEGIN CERTIFICATE", data)
        self.assertEqual(mode, 0o600)

    def test_only_unrestricted_tls_grants_are_exportable(self):
        grant = {"kSecTrustSettingsPolicy": SSL_POLICY, "kSecTrustSettingsResult": 1}
        self.assertTrue(permits_tls({"trustSettings": [grant]}))
        for restriction in ({"kSecTrustSettingsResult": 3}, {"kSecTrustSettingsPolicyString": "localhost"},
                            {"kSecTrustSettingsApplication": b"app"}, {"kSecTrustSettingsKeyUsage": 1}):
            self.assertFalse(permits_tls({"trustSettings": [grant, {**grant, **restriction}]}))
        self.assertFalse(permits_tls({"trustSettings": [{"kSecTrustSettingsPolicy": b"code-signing"}]}))
        self.assertFalse(permits_tls({"trustSettings": [{**grant, "kSecTrustSettingsPolicyName": "sslClient"}]}))

    @unittest.skipUnless(shutil.which("node") and shutil.which("openssl"), "需要本机 Node 和 OpenSSL")
    def test_pi_node_uses_configured_ca_for_tls(self):
        with ControlledProvider(tls=True) as provider:
            script = ("const tls = require('node:tls'); const url = new URL(process.argv[1]);"
                      "const socket = tls.connect({host: url.hostname, port: url.port}, () => socket.end());"
                      "socket.on('error', () => process.exit(1))")
            cmd = [shutil.which("node"), "-e", script, provider.url]
            env = {"SSL_CERT_FILE": str(provider.cert)}
            self.assertNotEqual(subprocess.run(cmd, env={}, timeout=5).returncode, 0)
            configure_tls("pi", self.root, env)
            subprocess.run(cmd, env=env, check=True, timeout=5)

    def test_steering_permission_and_seal(self):
        sid, aid = str(uuid4()), str(uuid4())
        key = "test/" + sid
        actor = control.AttemptControl({"taskId": sid, "attemptId": aid})
        with transaction(write=True) as db:
            control.open_events(db)
            put(db, "acp-session", sid, {"key": key})
            put(db, "task", key, {"runId": "run", "status": "running", "stages": [{"status": "running", "steps": [{"branches": [{"attempts":
                [{"attemptId": aid, "sessionId": "child", "status": "running"}]}]}]}]})
            actor.bind(db, False, [])
            receipt = control.enqueue(db, sid, None, "use latest decision", "run")
            self.assertEqual(receipt["version"], 1)
            self.assertEqual(get(db, "task", key)["decisions"][0]["text"], "use latest decision")
        options = [{"optionId": "read-once", "name": "Read", "kind": "allow_once"}]
        key = actor.ask("read local result", options, fingerprint="a" * 64)
        other = actor.ask("read another input", options, fingerprint="b" * 64)
        old = actor.ask("old preview", options)
        with transaction(write=True) as db:
            with self.assertRaises(ExpertError):
                control.permission_answer(db, sid, aid, old, "read-once")
            with self.assertRaises(ExpertError):
                control.permission_answer(db, sid, aid, key, "wrong")
            control.permission_answer(db, sid, aid, key, "read-once")
            with self.assertRaises(ExpertError):
                control.permission_answer(db, sid, aid, key, "read-once")
        self.assertIsNone(actor.take_answer(other))
        self.assertEqual(actor.take_answer(key)["answer"], "read-once")
        self.assertIsNone(actor.take_answer(key))
        with transaction() as db:
            receipts = {r["id"]: r for r in control.permission_page(db, sid)["receipts"]}
            self.assertEqual((receipts[key]["status"], receipts[other]["status"]), ("returning", "pending"))
        actor.returned(key)
        with transaction() as db:
            row = next(r for r in control.permission_page(db, sid)["receipts"] if r["id"] == key)
            self.assertEqual((row["status"], row["answer"], row["title"]), ("returned", "read-once", "read local result"))
        self.assertEqual(actor.next_input(live=False)["text"], "use latest decision")
        self.assertIsNone(actor.next_input(live=False))
        with transaction(write=True) as db, self.assertRaises(ExpertError):
            control.enqueue(db, sid, aid, "late", "run")

    def test_wire_permission_preview_decision_and_written_response(self):
        def content(text):
            return [{"type": "content", "content": {"type": "text", "text": text}}]
        self.assertTrue(text_permission_scope(content('{"network": {\n  "enabled": true}}')))
        self.assertFalse(text_permission_scope(content("Additional sandbox permissions")))
        sid, aid = str(uuid4()), str(uuid4())
        actor = control.AttemptControl({"taskId": sid, "attemptId": aid, "runId": "run"})
        client = AdapterClient(actor)
        client.session = "child"
        with transaction(write=True) as db:
            control.open_events(db)
            put(db, "acp-session", sid, {"key": sid})
            put(db, "task", sid, {"status": "running", "stages": [{"steps": [{"branches": [{"attempts": [
                {"attemptId": aid, "status": "running", "sessionId": "child"}]}]}]}]})
            actor.bind(db, False, [])
        options = [{"optionId": k, "name": k, "kind": k + "_once"} for k in ("allow", "reject")]

        async def decide(wire, permissions, choice):
            ident = str(wire)
            client.observe(StreamEvent(StreamDirection.INCOMING, {"method": "session/update", "params": {
                "sessionId": "child", "update": {"sessionUpdate": "tool_call", "toolCallId": ident,
                "rawInput": {"permissions": permissions}}}}))
            call = {"toolCallId": ident, "title": "Additional sandbox permissions"}
            msg = {"method": "session/request_permission", "id": wire, "params": {
                "sessionId": "child", "toolCall": call, "options": options}}
            client.observe(StreamEvent(StreamDirection.INCOMING, msg))
            decision = asyncio.create_task(client.request_permission("child", schema.ToolCallUpdate.model_validate(call),
                [schema.PermissionOption.model_validate(o) for o in options]))
            await asyncio.sleep(0)
            with transaction(write=True) as db:
                receipt = control.permission_page(db, sid)["receipts"][0]
                self.assertEqual(receipt["adapterRequestId"], wire)
                self.assertEqual(len(receipt["requestSha256"]), 64)
                if choice == "allow":
                    self.assertEqual(json.loads(receipt["title"])["toolCall"]["rawInput"]["permissions"], permissions)
                else:
                    self.assertEqual([o["optionId"] for o in receipt["options"]], ["reject"])
                control.permission_answer(db, sid, aid, receipt["id"], choice)
            response = await asyncio.wait_for(decision, 2)
            with transaction() as db:
                self.assertEqual(control.permission_page(db, sid, request_id=receipt["id"])["receipts"][0]["status"], "returning")
            client.observe(StreamEvent(StreamDirection.OUTGOING, {"id": wire, "result": response.model_dump(by_alias=True)}))
            with transaction() as db:
                saved = control.permission_page(db, sid, request_id=receipt["id"])["receipts"][0]
                self.assertEqual((saved["status"], saved["answer"], saved["toolCallId"]), ("returned", choice, ident))

        asyncio.run(decide(1, {"network": {"enabled": True}, "fileSystem": {"read": [f"/material/{i}" for i in range(12)]}}, "allow"))
        asyncio.run(decide(2, {"fileSystem": {"write": ["a" * 20000]}}, "reject"))

    @unittest.skipUnless(executable("codex") and shutil.which("codex") and
        (Path("/usr/bin/sandbox-exec").exists() or shutil.which("bwrap") and shutil.which("pasta")), "缺少本机 ACP 依赖")
    def test_second_incompatible_stage_is_rejected_before_registration(self):
        definition = {"id": "example", "sourceRoot": str(self.root), "design": {"title": "示例", "stages": [
            {"id": "first", "runner": "codex"}, {"id": "last", "runner": "codex", "settings": {"provider": "explicit"}}]}}
        with transaction(write=True) as db:
            put(db, "release", definition["id"], definition)
            with self.assertRaisesRegex(ExpertError, "provider"):
                create(db, {"cwd": str(self.root), "_meta": {"workbench": {"workspace": definition["id"]}}})
            for kind in ("acp-session", "task-definition", "task"):
                self.assertEqual(records(db, kind), [])

    def test_long_business_failure_commits_terminal_state(self):
        sid, owner = str(uuid4()), str(uuid4())
        reason = "业务失败" * 4000
        with transaction(write=True) as db:
            control.open_events(db)
            put(db, "task", sid, {"taskId": sid, "runId": "run", "owner": owner, "pid": os.getpid(),
                "status": "running", "transport": "acp", "stages": [], "events": []})
        finish_task(sid, owner, "failed", reason)
        with transaction() as db:
            task = get(db, "task", sid)
            self.assertEqual((task["status"], task["reason"]), ("failed", reason))
            self.assertEqual(control.timeline(db, sid, 0)[0][1], reason[:2048])

    def test_reconcile_rejects_an_old_run_and_a_live_host(self):
        sid, run = str(uuid4()), str(uuid4())
        key = "test/" + sid
        with transaction(write=True) as db:
            put(db, "acp-session", sid, {"key": key})
            put(db, "task", key, {"taskId": sid, "runId": run, "workspace": "test", "status": "running",
                "input": "核对", "createdAt": "", "updatedAt": "", "pid": os.getpgrp()})
            with self.assertRaisesRegex(ExpertError, "已切换 Run"):
                reconcile_session(db, sid, str(uuid4()))
            with self.assertRaisesRegex(ExpertError, "已切换 Run"):
                cancel(db, sid, str(uuid4()))
            with self.assertRaisesRegex(ExpertError, "已切换 Run"):
                control.enqueue(db, sid, None, "过期要求", str(uuid4()))
            with self.assertRaisesRegex(ExpertError, "宿主已退出"):
                reconcile_session(db, sid, run)
            self.assertEqual(get(db, "task", key)["status"], "running")

    def test_file_pages_and_namespaced_models(self):
        row = {"attemptId": "attempt", "stageId": "stage", "stepId": "step", "public": True,
               "files": [{"fileId": "body", "label": "result.md"}, {"fileId": "internal", "label": "private.md"}],
               "artifacts": [{"label": "公开文件", "url": "https://example.org/report"}]}
        task = {"results": [row] * 2048}
        first = control.file_page(task, 0)
        self.assertEqual({f["name"] for f in first["files"]}, {"result.md", "公开文件"})
        self.assertEqual((len(first["files"]), first["nextFile"]), (30, 30))
        self.assertIsNone(control.file_page(task, 4080)["nextFile"])
        ids = ["openrouter/vendor/model", "vendor/model", "other/model"]
        self.assertEqual(resolve_pi_model(ids, "vendor/model", "openrouter", ""), ids[0])
        self.assertEqual(resolve_pi_model(ids, "model", "vendor", ""), ids[1])
        with self.assertRaises(ExpertError):
            resolve_pi_model(ids, "vendor/model", None, "")
        with self.assertRaises(ExpertError):
            resolve_pi_model(ids, "model", None, "")

    @unittest.skipUnless(executable("pi") and shutil.which("pi") and
        (Path("/usr/bin/sandbox-exec").exists() or shutil.which("bwrap") and shutil.which("pasta")), "缺少本机 Pi ACP 依赖")
    def test_pi_session_binds_file_only_stage_before_prompt(self):
        saved = dict(os.environ)
        self.addCleanup(os.environ.update, saved)
        self.addCleanup(os.environ.clear)
        os.environ.clear()
        os.environ.update(PATH=saved["PATH"], HOME=str(self.root), PI_CODING_AGENT_DIR=str(self.root / "pi"),
            SN_EXPERT_DATA_DIR=str(self.root / "state"), OPENAI_API_KEY="offline-test")
        directory = self.root / "attempt"
        directory.mkdir()
        (directory / "request.md").touch()
        material = self.root / "material"
        material.mkdir()
        selected = []
        def bound(session, model, steering):
            selected.append((session, model))
            # 在首个模型回合前结束；建会话、模型回读和工具配置均走本机适配器。
            raise asyncio.CancelledError
        with self.assertRaises(asyncio.CancelledError):
            asyncio.run(AcpRunner("pi", {}).run("", bound, directory=directory, writable=[], readonly=[],
                control=control.AttemptControl({"taskId": "test", "attemptId": "attempt"}),
                material=material, upstream=self.root / "upstream"))
        self.assertTrue(selected[0][0])
        self.assertTrue(selected[0][1].startswith("openai/"))

    def test_ws_origin_and_session_replay_without_dispatch(self):
        http = self.enterContext(TestClient(app, base_url="http://127.0.0.1", client=("127.0.0.1", 4891)))
        url = "ws://127.0.0.1/api/acp"
        with self.assertRaises(WebSocketDisconnect), http.websocket_connect(url, headers={"origin": "https://example.org"}):
            pass
        sid = str(uuid4())
        with transaction(write=True) as db:
            control.open_events(db)
            put(db, "acp-session", sid, {"key": "test/" + sid, "cwd": str(self.root)})
            control.record(db, sid, "saved event")
        for cursor in (0, 1):
            with http.websocket_connect(url) as ws:
                ws.send_json({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": 1}})
                self.assertEqual(ws.receive_json()["result"]["protocolVersion"], 1)
                ws.send_json({"jsonrpc": "2.0", "id": 2, "method": "session/load", "params": {"cwd": str(self.root),
                    "sessionId": sid, "mcpServers": [], "_meta": {"workbench": {"after": cursor}}}})
                if not cursor:
                    self.assertEqual(ws.receive_json()["params"]["update"]["content"]["text"].strip(), "saved event")
                self.assertEqual(ws.receive_json()["id"], 2)
                self.assertEqual(ws.receive_json()["params"]["status"], "ready")
        with transaction() as db:
            self.assertIsNone(find(db, "task", "test/" + sid))
