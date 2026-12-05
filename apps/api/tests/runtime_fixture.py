"""Task-private paths and a loopback Provider; never uses the active Runtime home."""
from __future__ import annotations

import json
import os
import tempfile
import threading
from contextlib import ExitStack, contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch


@contextmanager
def fixture_termination():
    """Let a server's re-raised SIGTERM unwind and close only owned resources."""
    import signal

    def interrupted(_signum, _frame):
        raise KeyboardInterrupt

    previous = signal.signal(signal.SIGTERM, interrupted)
    try:
        yield
    finally:
        signal.signal(signal.SIGTERM, previous)


class IsolatedWorkbench:
    """Patch API state only; project registry fixtures remain under the same temp root."""

    def __enter__(self):
        from apps.api import workbench_config, workbench_support

        self.stack = ExitStack()
        self.root = Path(self.stack.enter_context(tempfile.TemporaryDirectory(prefix="sn-wb-test-"))).resolve()
        self.runtime_home = self.root / "runtime"
        self.api_state = self.root / "api-state"
        self.projects = self.root / "projects"
        for directory in (self.runtime_home, self.api_state, self.projects):
            directory.mkdir(mode=0o700)
        self.stack.enter_context(patch.dict("os.environ", {"SN_CLI_HOME": str(self.runtime_home),
                                                          "SN_EXPERT_DATA_DIR": str(self.api_state / "experts")}))
        self.stack.enter_context(patch.object(workbench_support, "API_STATE_DIR", self.api_state))
        self.stack.enter_context(patch.object(workbench_support, "CONFIG_PATH", self.api_state / "config.json"))
        self.stack.enter_context(patch.object(workbench_config, "CONFIG_PATH", self.api_state / "config.json"))
        for project in ("baigong", "sample", "other"):
            (self.projects / project).mkdir()
        return self

    def __exit__(self, *args):
        return self.stack.__exit__(*args)


class ControlledProvider:
    """Only loopback, ephemeral port, fixed safe response and explicit hold/fail modes."""

    def __init__(self, *, tls=False):
        self.tls = tls

    def __enter__(self):
        self.requests = []
        self.mode = "completed"
        self.release = threading.Event()
        fixture = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *_args):
                pass

            def do_POST(self):
                length = int(self.headers.get("Content-Length", "0"))
                payload = json.loads(self.rfile.read(length) or b"{}")
                # Do not retain headers, tokens or any production source material.
                fixture.requests.append({"path": self.path, "body": payload})
                if fixture.mode == "hold":
                    fixture.release.wait(timeout=20)
                failed = fixture.mode == "failed"
                body = {"error": {"message": "controlled failure", "type": "fixture"}} if failed else {
                    "id": "fixture-response", "object": "chat.completion", "created": 1,
                    "model": "fixture", "choices": [{"index": 0, "finish_reason": "stop",
                        "message": {"role": "assistant", "content": "隔离验证完成"}}],
                    "usage": {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2},
                }
                raw = json.dumps(body, ensure_ascii=False).encode()
                self.send_response(503 if failed else 200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                try:
                    self.wfile.write(raw)
                except (BrokenPipeError, ConnectionResetError):
                    pass

        self.tls_directory = None
        context = None
        if self.tls:
            import ssl
            import subprocess
            supplied = os.environ.get("SN_WB_FIXTURE_TLS_DIR", "")
            if supplied:
                directory = Path(supplied)
                if not directory.is_absolute() or not directory.is_dir():
                    raise ValueError("SN_WB_FIXTURE_TLS_DIR must be an existing absolute private directory")
                directory = directory.resolve()
                if directory.stat().st_uid != os.getuid() or directory.stat().st_mode & 0o077:
                    raise ValueError("SN_WB_FIXTURE_TLS_DIR must be owned by this user with private permissions")
                self.cert, key = directory / "fixture-ca.pem", directory / "fixture-key.pem"
                for material in (self.cert, key):
                    if material.is_symlink() or not material.is_file():
                        raise ValueError("fixture TLS material must be regular local files")
                if key.stat().st_uid != os.getuid() or key.stat().st_mode & 0o077:
                    raise ValueError("fixture TLS key must be owned by this user with private permissions")
            else:
                self.tls_directory = tempfile.TemporaryDirectory(prefix="sn-wb-tls-")
                self.cert = Path(self.tls_directory.name) / "fixture-ca.pem"
                key = Path(self.tls_directory.name) / "fixture-key.pem"
            try:
                if not supplied:
                    subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes",
                        "-keyout", str(key), "-out", str(self.cert), "-days", "1", "-subj", "/CN=localhost",
                        "-addext", "subjectAltName=IP:127.0.0.1"], check=True, capture_output=True)
                    key.chmod(0o600)
                context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
                context.load_cert_chain(self.cert, key)
            except BaseException:
                if self.tls_directory:
                    self.tls_directory.cleanup()
                raise
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        if context:
            self.server.socket = context.wrap_socket(self.server.socket, server_side=True)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.url = f"{'https' if self.tls else 'http'}://127.0.0.1:{self.server.server_port}"
        return self

    def __exit__(self, *_args):
        self.release.set()
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=5)
        if self.tls_directory:
            self.tls_directory.cleanup()


class ProjectWorkbenchFixture(IsolatedWorkbench):
    """Actual project registry parsing over temporary files, not production data."""
    def __enter__(self):
        super().__enter__()
        try:
            from apps.api import file_browser, projects, workbench
            from apps.workspace import project_scope
            self.workbench_root = self.root / "workbench"
            config = self.workbench_root / "configs" / "projects"
            config.mkdir(parents=True)
            self.extra_root = self.root / "extra-workspace"
            self.extra_root.mkdir()
            for module, field, value in (
                (project_scope, "ROOT", self.workbench_root),
                (project_scope, "PROJECTS_CONFIG", config),
                (file_browser, "ROOT", self.workbench_root),
            ):
                self.stack.enter_context(patch.object(module, field, value))
            self.stack.enter_context(patch.object(projects, "_runtime_workspace_config",
                                                   return_value={"extra_allowed_roots": [str(self.extra_root)]}))
            for project, title in (("global", "司南"), ("baigong", "百工"), ("sample", "示例"), ("other", "其他")):
                if project != "global":
                    (self.workbench_root / project).mkdir()
                (config / f"{project}.yaml").write_text(f"title: {title}\ndomain: fixture\n", encoding="utf-8")
                scope = project_scope.get_project(project)
                for directory in (scope.outputs_root, scope.knowledge_root / "inbox", scope.documents_root):
                    directory.mkdir(parents=True, exist_ok=True)
                (scope.outputs_root / "fixture.md").write_text(f"# {title}隔离产物\n", encoding="utf-8")
            (self.extra_root / "outputs").mkdir()
            (self.extra_root / "outputs" / "fixture.md").write_text("# 纯 Runtime 产物\n", encoding="utf-8")
            return self
        except BaseException:
            self.stack.close()
            raise


class RealRuntimeFixture(ProjectWorkbenchFixture):
    """One explicitly supplied test binary, one owned server, public I/O only."""
    def __init__(self, binary: str):
        self.binary = Path(binary).resolve(strict=True)
        self.server_binary = self.binary.with_name("sn-server")
        if not self.server_binary.is_file():
            raise ValueError("test sn-server must be next to explicit SN_CLI_BIN")

    def __enter__(self):
        super().__enter__()
        try:
            import os
            import socket
            import subprocess
            import sys
            import time
            import httpx
            from apps.api import health, workbench, workbench_config
            from apps.workspace.sn_cli import SnCLIClient
            self.provider = self.stack.enter_context(ControlledProvider(tls=True))
            configs = self.runtime_home / "configs"
            configs.mkdir()
            api_profile = {"type": "api", "driver": "openai",
                "endpoint": self.provider.url + "/v1/chat/completions", "model": "fixture", "timeout": "30s"}
            (configs / "api-cx.json").write_text(json.dumps(api_profile), encoding="utf-8")
            command = self.root / "codex"
            command.write_text(f"#!{sys.executable}\n" + "\n".join([
                "import json, sys, time",
                "content = ' '.join(sys.argv[1:]) + sys.stdin.read()",
                "time.sleep(120) if '[fixture:hold]' in content else None",
                "sys.exit(7) if '[fixture:fail]' in content else None",
                "print(json.dumps({'type':'item.completed','item':{'type':'agent_message','text':'隔离 CLI 验证完成'}}))",
                "print(json.dumps({'type':'turn.completed'}))",
            ]) + "\n", encoding="utf-8")
            command.chmod(0o700)
            (configs / "cx-deep.json").write_text(json.dumps({"type": "cli", "command": str(command),
                                                          "args": [], "env": {}}), encoding="utf-8")
            (self.runtime_home / "runtime.json").write_text(json.dumps({
                "agent": {"tools": [], "workspace_roots": [str(self.workbench_root), str(self.extra_root)]},
                "scheduler": {"workers": 2, "poll_interval": "50ms"},
                "run": {"reaper": {"interval": "0"}}
            }), encoding="utf-8")
            with socket.socket() as reservation:
                reservation.bind(("127.0.0.1", 0))
                port = reservation.getsockname()[1]
            self.runtime_url = f"http://127.0.0.1:{port}"
            self.stack.enter_context(patch.dict(os.environ, {
                "SN_CLI_BIN": str(self.binary), "HTTP_ADDR": f"127.0.0.1:{port}",
                "SN_SERVER_TOKEN": "fixture-only-token", "SSL_CERT_FILE": str(self.provider.cert),
            }))
            self.server_log = self.stack.enter_context((self.root / "server-stderr.log").open("w+"))
            self.process = subprocess.Popen([str(self.server_binary)], cwd=self.workbench_root,
                env={key: os.environ[key] for key in ("PATH", "SN_CLI_HOME", "HTTP_ADDR", "SN_SERVER_TOKEN", "SSL_CERT_FILE") if key in os.environ},
                stdout=self.server_log, stderr=self.server_log)
            self.stack.callback(self._stop_server)
            self.client = SnCLIClient(self.binary)
            for module, field in ((workbench, "HISTORY_RUNTIME"), (workbench_config, "SN_CLI"), (health, "SN_CLI")):
                self.stack.enter_context(patch.object(module, field, self.client))
            self.stack.enter_context(patch.object(health, "ROOT", self.workbench_root))
            self.stack.enter_context(patch.object(workbench_config, "_PROFILE_CACHE", (0.0, [])))
            self.stack.enter_context(patch.object(workbench_config, "_PROFILE_CACHE_LOADED", False))
            (self.api_state / "config.json").write_text('{"chat_profile":"api-cx"}', encoding="utf-8")
            deadline = time.monotonic() + 15
            with httpx.Client(trust_env=False, timeout=1) as http:
                while time.monotonic() < deadline:
                    if self.process.poll() is not None:
                        self.server_log.seek(0)
                        raise RuntimeError("isolated server failed: " + self.server_log.read(2000))
                    try:
                        if http.get(self.runtime_url + "/readyz", headers={"Authorization": "Bearer fixture-only-token"}).status_code == 200:
                            break
                    except httpx.HTTPError:
                        pass
                    time.sleep(0.05)
                else:
                    raise RuntimeError("isolated Runtime readiness timed out")
            if not self.client.readiness()["execution_ready"]:
                raise RuntimeError("isolated Runtime public v9 probe failed")
            self.receipts = []
            return self
        except BaseException:
            self.stack.close()
            raise

    def _stop_server(self):
        import subprocess
        if self.process.poll() is None:
            self.process.terminate()
            try:
                self.process.wait(timeout=12)
            except subprocess.TimeoutExpired:
                self.process.kill()
                self.process.wait(timeout=3)

    def settle(self, run_id: str, expected: str):
        import time
        deadline = time.monotonic() + 35
        while time.monotonic() < deadline:
            value = self.client.get_run(run_id)
            if value.get("settled_sequence"):
                if value["state"] != expected:
                    error = value.get("error") or {}
                    print("RUNTIME_V9_FAILED_RECEIPT=" + json.dumps({"run_id": run_id, "state": value["state"], "error_code": error.get("code"), "settled_sequence": str(value["settled_sequence"])}), flush=True)
                    raise AssertionError(f"{run_id}: expected {expected}, got {value['state']}: {error.get('code')} {error.get('message')}")
                receipt = {"run_id": run_id, "session_id": value.get("session_id"),
                           "state": value["state"], "settled_sequence": str(value["settled_sequence"])}
                self.receipts.append(receipt)
                return value
            time.sleep(0.05)
        raise AssertionError(f"{run_id}: no durable settlement within test budget")


def serve_fixture(binary: str):
    """Serve built UI and unchanged product routes on a task-private random port."""
    import asyncio
    import os
    import socket
    import uvicorn
    from fastapi import FastAPI
    from fastapi.staticfiles import StaticFiles
    from apps.api import main, workbench
    from apps.workspace.paths import WB_ROOT
    with RealRuntimeFixture(binary) as fixture:
        (fixture.api_state / "config.json").write_text('{"chat_profile":"cx-deep"}', encoding="utf-8")
        for index in range(22):
            row = fixture.client.submit_turn("", profile="cx-deep", project_id="",
                cwd=fixture.workbench_root, content=f"分页夹具 {index + 1}")
            fixture.settle(row["run_id"], "completed")
        app = FastAPI()
        app.router.routes.extend(route for route in main.app.routes if getattr(route, "path", "") != "/")
        app.exception_handlers.update(main.app.exception_handlers)
        app.mount("/", StaticFiles(directory=WB_ROOT / "ui" / "dist", html=True), name="ui")
        # Do not consult real scheduler data for a UI fixture.
        fixture.stack.enter_context(patch.object(workbench, "_scheduler_registry_payload", return_value={"jobs": []}))
        with socket.socket() as listener:
            listener.bind(("127.0.0.1", 0))
            listener.listen(128)
            port = listener.getsockname()[1]
            manifest = {"url": f"http://127.0.0.1:{port}", "runtime_url": fixture.runtime_url,
                        "root": str(fixture.root), "workspace": str(fixture.workbench_root),
                        "extra_workspace": str(fixture.extra_root), "process_id": os.getpid()}
            manifest_path = os.environ.get("SN_WB_FIXTURE_MANIFEST")
            if manifest_path:
                Path(manifest_path).write_text(json.dumps(manifest, indent=2), encoding="utf-8")
            print(json.dumps(manifest), flush=True)
            server = uvicorn.Server(uvicorn.Config(app, log_level="warning", timeout_graceful_shutdown=3))
            asyncio.run(server.serve(sockets=[listener]))


if __name__ == "__main__":
    import argparse
    import os
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--serve", action="store_true")
    args = parser.parse_args()
    binary = os.environ.get("SN_CLI_BIN", "")
    if not args.serve or not binary:
        parser.error("--serve and explicit SN_CLI_BIN are required; active Runtime is never used")
    try:
        with fixture_termination():
            serve_fixture(binary)
    except KeyboardInterrupt:
        pass
