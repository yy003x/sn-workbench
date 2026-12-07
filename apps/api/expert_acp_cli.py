import argparse
import asyncio
import json
import sys
from pathlib import Path
from urllib.parse import quote

import httpx
import websockets


def arguments(argv):
    parser = argparse.ArgumentParser(prog="expert.sh acp")
    commands = parser.add_subparsers(dest="action", required=True)
    start = commands.add_parser("start", help="新建任务，返回主会话 ID")
    start.add_argument("prompt")
    start.add_argument("--cwd", type=Path)
    start.add_argument("--workspace")
    start.add_argument("--runner", choices=["codex", "claude", "pi"])
    start.add_argument("--model")
    for name in ("watch", "steer", "cancel", "answer", "receipt"):
        cmd = commands.add_parser(name)
        cmd.add_argument("session")
        if name == "steer":
            cmd.add_argument("prompt")
            cmd.add_argument("--attempt")
        if name in ("answer", "receipt"):
            cmd.add_argument("permission")
        if name == "answer":
            cmd.add_argument("option")
    return parser.parse_args(argv)


async def run(api, args):
    try:
        return await connected_run(api, args)
    except (websockets.ConnectionClosed, TimeoutError, EOFError) as exc:
        sid = getattr(args, "session", None)
        hint = f"，可使用 watch {sid} 核对" if sid else ""
        raise ValueError("连接结束或超时，操作结果未确认" + hint) from exc


async def connected_run(api, args):
    url = api + "/acp"
    async with httpx.AsyncClient(trust_env=False) as http:
        path = url if args.action == "start" else url + "/sessions/" + quote(args.session, safe="")
        if args.action == "receipt":
            response = await http.get(path + "/permissions", params={"request_id": args.permission})
            response.raise_for_status()
            rows = response.json()["receipts"]
            if not rows:
                raise ValueError("此会话没有该权限请求的回执")
            return print(json.dumps(rows[0], ensure_ascii=False, indent=2))
        response = await http.get(path)
        response.raise_for_status()
        info = response.json()
    async with websockets.connect(url.replace("http://", "ws://", 1), proxy=None) as ws:
        async def send(**kwargs):
            await ws.send(json.dumps({"jsonrpc": "2.0", **kwargs}, ensure_ascii=False))

        async def request(i, method, params):
            await send(id=i, method=method, params=params)
            while True:
                msg = json.loads(await ws.recv())
                if msg.get("id") == i and "method" not in msg:
                    if "error" in msg:
                        raise ValueError(msg["error"]["message"])
                    return msg["result"]
                display(msg)

        def display(msg):
            if args.action != "watch":
                return
            params = msg.get("params", {})
            if msg.get("method") == "session/update":
                print(params["update"]["content"]["text"].rstrip(), flush=True)
            elif msg.get("method") == "session/request_permission":
                print("权限请求", msg["id"], params["toolCall"]["title"], flush=True)
                for option in params["options"]:
                    print(" ", option["optionId"], option["name"], flush=True)

        await request(1, "initialize", {"protocolVersion": 1, "clientCapabilities": {}})
        if args.action == "start":
            choice = {k: v for k in ("runner", "model", "workspace") if (v := getattr(args, k))}
            workflow = next((w for w in info["workflows"] if w["id"] == args.workspace), {})
            cwd = str(args.cwd.expanduser().resolve()) if args.cwd else workflow.get("cwd", info["cwd"])
            session = await request(2, "session/new", {"cwd": cwd, "mcpServers": [], "_meta": {"workbench": choice}})
            sid = session["sessionId"]
            args.session = sid
            path = url + "/sessions/" + quote(sid, safe="")
            await send(id=3, method="session/prompt", params={"sessionId": sid, "prompt": [{"type": "text", "text": args.prompt}]})
        else:
            sid = args.session
            await request(2, "session/load", {"sessionId": sid, "cwd": info["cwd"], "mcpServers": [],
                "_meta": {"workbench": {"runId": info.get("runId")}}})
            if args.action == "steer":
                return print(await request(3, "_workbench/steer", {"sessionId": sid, "runId": info.get("runId"), "attemptId": args.attempt,
                    "prompt": [{"type": "text", "text": args.prompt}]}))
            if args.action == "cancel":
                return print(await request(3, "_workbench/cancel", {"sessionId": sid, "runId": info.get("runId")}))
        answered = False
        async with asyncio.timeout(12 if args.action == "answer" else None):
            async for packet in ws:
                msg = json.loads(packet)
                if msg.get("error"):
                    raise ValueError(msg["error"]["message"])
                params, method = msg.get("params", {}), msg.get("method")
                display(msg)
                if args.action == "start" and method == "_workbench/accepted" and params.get("sessionId") == sid and params.get("runId"):
                    return print(sid, flush=True)
                if (args.action == "answer" and answered and method == "_workbench/permission_decision"
                        and params.get("id") == args.permission and params.get("answer") == args.option):
                    return print("权限决定已登记", args.permission, args.option)
                if args.action == "answer" and method == "session/request_permission" and msg["id"] == args.permission:
                    if args.option not in [o["optionId"] for o in params["options"]]:
                        raise ValueError("无效的权限选项")
                    await send(id=msg["id"], result={"outcome": {"outcome": "selected", "optionId": args.option}})
                    answered = True
                if method == "_workbench/state":
                    if params.get("fetchSnapshot"):
                        async with httpx.AsyncClient(trust_env=False) as http:
                            response = await http.get(path)
                            response.raise_for_status()
                            params = response.json()
                    status = params["status"]
                    if args.action == "answer" and not answered:
                        pending = [p for a in params["attempts"] for p in a["permissions"]]
                        if all(p.get("id") != args.permission or "answer" in p for p in pending):
                            raise ValueError("权限请求已处理或失效")
                    if args.action == "watch" and status not in ("starting", "running", "stopping"):
                        print(status, params.get("reason") or "")
                        page = params
                        async with httpx.AsyncClient(trust_env=False) as http:
                            while True:
                                for file in page["files"]:
                                    print(file["name"], file["url"] if file.get("external") else url.split("/api/")[0] + file["url"])
                                if page.get("nextFile") is None:
                                    break
                                response = await http.get(path + "/files", params={"run_id": params["runId"], "offset": page["nextFile"]})
                                response.raise_for_status()
                                page = response.json()
                        if status in ("failed", "degraded"):
                            raise ValueError(params.get("reason") or status)
                        return
            raise EOFError


if __name__ == "__main__":
    try:
        asyncio.run(run(sys.argv[1], arguments(sys.argv[2:])))
    except (ValueError, OSError, httpx.HTTPError, websockets.WebSocketException) as exc:
        sys.exit(str(exc) or type(exc).__name__)
