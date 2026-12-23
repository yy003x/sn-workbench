#!/usr/bin/env bash
# 用户示例（T11、AC12）：用 curl 经 Unix socket 请求已在运行的服务，让 Claude 以 read-only
# 在工作区里执行「看看当前项目实现了什么」，最多等 15 分钟。
# 要求轮次 succeeded 且 result_text 非空：成功时输出会话 id 和结果，否则以非 0 退出。
#
# 用法：scripts/user-example.sh [模型] [工作区] [数据目录]
#   模型      默认从 Claude 当前的模型列表里按显示名选 Opus 5.5（列表里有 claude-opus-5-5 时用它）。
#             取值会变，例如别名 opus 在同一天里先后显示为 Opus 5.5 和 Opus 5.6，所以不写死
#   工作区    默认本仓库的根目录
#   数据目录  默认 $SN_WORKBENCH_HOME，没有设置时为 ~/.sn/workbench
# 服务要先用 make start 启动。会产生费用（Opus，约 0.4 美元一次）。
set -euo pipefail

if [[ ${1:-} == -h || ${1:-} == --help ]]; then
  sed -n '2,11p' "$0" | sed 's/^# \{0,1\}//'
  exit 0
fi

model=${1:-}
workspace=${2:-$(cd "$(dirname "$0")/.." && pwd)}
data_dir=${3:-${SN_WORKBENCH_HOME:-$HOME/.sn/workbench}}
prompt='看看当前项目实现了什么'

for cmd in curl python3; do
  if ! command -v "$cmd" >/dev/null 2>&1; then
    echo "缺少 $cmd" >&2
    exit 1
  fi
done

# socket 路径以 endpoint.json 为准（配置里可以改 listen.unix），没有时用数据目录下的 workbench.sock。
sock=$(python3 -I -c '
import json, sys
try:
    with open(sys.argv[1], encoding="utf-8") as f:
        print(json.load(f).get("unix") or sys.argv[2])
except FileNotFoundError:
    print(sys.argv[2])
' "$data_dir/endpoint.json" "$data_dir/workbench.sock")
if [[ ! -S $sock ]]; then
  echo "服务没有运行：$sock 不存在，先运行 make start" >&2
  exit 1
fi

if [[ -z $model ]]; then
  model=$(curl -sS --noproxy '*' --unix-socket "$sock" --max-time 30 http://local/api/agents | python3 -I -c '
import json, sys
agents = json.load(sys.stdin)["agents"]
claude = next((a for a in agents if a["id"] == "claude"), None)
if claude is None or not claude["available"]:
    sys.exit("claude 不可用：%s" % ((claude or {}).get("unavailable_reason") or "没有注册"))
values = [o for c in claude.get("config_options") or [] if c.get("category") == "model" for o in c.get("options") or []]
pinned = [o["value"] for o in values if o["value"] == "claude-opus-5-5"]
named = [o["value"] for o in values if (o.get("name") or "").strip() == "Opus 5.5"]
if not (pinned or named):
    listing = "、".join("%s（%s）" % (o["value"], o.get("name")) for o in values)
    sys.exit("Claude 的模型列表里没有 Opus 5.5，可选：%s" % listing)
print((pinned or named)[0])
')
fi

tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT

python3 -I -c '
import json, sys
model, workspace, prompt = sys.argv[1:4]
body = {"agent": "claude", "workspace": workspace, "model": model, "mode": "read-only", "prompt": prompt}
json.dump(body, sys.stdout)
' "$model" "$workspace" "$prompt" >"$tmp/request.json"

echo "执行器 claude，模型 $model，权限档 read-only，工作区 $workspace" >&2
echo "指令：$prompt（最多等 15 分钟）" >&2
status=$(curl -sS --noproxy '*' --unix-socket "$sock" --max-time 960 -X POST 'http://local/api/sessions?wait=15m' \
  -H 'Content-Type: application/json' --data-binary "@$tmp/request.json" \
  -o "$tmp/response.json" -w '%{http_code}')

python3 -I -c '
import json, sys

sys.stdout.reconfigure(encoding="utf-8")
sys.stderr.reconfigure(encoding="utf-8")
status, path, data_dir = int(sys.argv[1]), sys.argv[2], sys.argv[3]
try:
    with open(path, encoding="utf-8") as f:
        body = json.load(f)
except (OSError, ValueError) as e:
    sys.exit(f"HTTP {status}：响应不是 JSON（{e}）")
if status >= 400 or "turn" not in body:
    code = body.get("code", "")
    detail = body.get("detail") or body.get("title", "")
    sys.exit(f"HTTP {status}：{code} {detail}")

sid = body["session"]["id"]
turn = body["turn"]
state = turn["status"]
text = (turn.get("result_text") or "").strip()
print(f"会话：{sid}")
print(f"状态：{state}")
if state == "succeeded" and text:
    print("结果：")
    print(text)
    sys.exit(0)
error = turn.get("error") or {}
reason = " ".join(v for v in (error.get("code"), error.get("message")) if v)
if state == "succeeded":
    reason = "result_text 为空"
elif state in ("queued", "running", "awaiting_approval"):
    reason = reason or "15 分钟内没有结束"
print(f"用户示例失败：{reason or state}", file=sys.stderr)
print(f"执行器的 stderr 日志：{data_dir}/logs/sessions/{sid}.stderr.log", file=sys.stderr)
sys.exit(1)
' "$status" "$tmp/response.json" "$data_dir"
