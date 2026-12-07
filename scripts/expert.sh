#!/bin/sh
set -eu

usage() {
  cat <<'EOF'
用法：sh scripts/expert.sh services|catalog
      sh scripts/expert.sh acp start|watch|steer|cancel|answer --help
      sh scripts/expert.sh chat [Workspace] | chat --resume 会话ID
      sh scripts/expert.sh agent|designer 操作 [JSON]
      sh scripts/expert.sh workspace|service 名称 操作 [JSON]
JSON 也可以从标准输入传入，默认 {}。SN_EXPERT_PROJECT 可指定项目，默认 global。
API 端口由 AGENT_WORKBENCH_API_PORT 指定。
EOF
}

segment() {
  case "$1" in ""|*[!A-Za-z0-9_-]*) usage >&2; exit 2 ;; esac
}

port=${AGENT_WORKBENCH_API_PORT:-8765}
case "$port" in ""|*[!0-9]*) usage >&2; exit 2 ;; esac
api_root="http://127.0.0.1:$port/api"
if [ "${SN_EXPERT_PROJECT:-global}" != global ]; then
  segment "$SN_EXPERT_PROJECT"
  api_root="$api_root/p/$SN_EXPERT_PROJECT"
fi

api() {
  curl --silent --show-error --fail-with-body --noproxy '*' -H 'Content-Type: application/json' \
    --data-binary @- "$api_root/$1"
}

chat() {
  command -v jq >/dev/null || { echo '终端对话需要 jq。' >&2; exit 1; }
  if [ "${1:-}" = --resume ]; then
    [ "$#" -eq 2 ] || { usage >&2; exit 2; }
    session=$2
  else
    [ "$#" -le 1 ] || { usage >&2; exit 2; }
    created=$(jq -n --arg w "${1:-}" '{profile:"orchestrator",workspace:(if $w=="" then null else $w end)}' | api agent/create)
    session=$(printf '%s' "$created" | jq -er '.id')
  fi
  printf '会话 %s（/exit 离开，chat --resume %s 接续）\n' "$session" "$session"
  revision=0
  count=0
  while :; do
    view=$(jq -n --arg id "$session" --argjson since "$revision" '{id:$id,since:$since}' | api agent/session)
    state=$(printf '%s' "$view" | jq -er '.session.state')
    if [ "$state" = running ]; then sleep 1; continue; fi
    printf '%s' "$view" | jq -r '.items[] | select(.kind=="assistant" or .kind=="notice" or .kind=="artifact") | .text // .summary // empty'
    revision=$(printf '%s' "$view" | jq -er '.session.rev')
    if [ "$state" = waiting ]; then
      card=$(printf '%s' "$view" | jq -c '.session.pendingCallId as $id | first(.items[] | select(.id==$id))')
      if [ -z "$card" ]; then revision=0; continue; fi
      call=$(printf '%s' "$card" | jq -er '.id')
      kind=$(printf '%s' "$card" | jq -er '.kind')
      if [ "$kind" = decision ]; then
        printf '%s' "$card" | jq -r '.question, (.options[]?)'
        printf '回答> '
        IFS= read -r reply || break
        [ "$reply" != /exit ] || break
        body=$(jq -n --arg id "$session" --arg c "$call" --arg a "$reply" '{id:$id,callId:$c,answer:$a}')
        op=answer
      else
        printf '%s' "$card" | jq '{name,target,args}'
        printf '允许这一次输入 allow，拒绝输入 deny> '
        IFS= read -r reply || break
        case "$reply" in allow|deny) ;; /exit) break ;; *) revision=0; continue ;; esac
        body=$(jq -n --arg id "$session" --arg c "$call" --arg d "$reply" '{id:$id,callId:$c,decision:$d}')
        op=permit
      fi
    else
      printf '你> '
      IFS= read -r reply || break
      case "$reply" in /exit) break ;; "") continue ;; esac
      count=$((count+1))
      body=$(jq -n --arg id "$session" --arg m "$reply" --arg r "$session-$$-$(date +%s)-$count" \
        '{id:$id,message:$m,requestId:$r}')
      op=send
    fi
    if ! response=$(printf '%s' "$body" | api "agent/$op"); then
      printf '%s\n' "$response" >&2
      return 1
    fi
  done
}

case "${1:-help}" in
  help|-h|--help) usage; exit 0 ;;
  acp) shift; exec "$(dirname "$0")/../.bin/agent_python" -m apps.api.expert_acp_cli "$api_root" "$@" ;;
  chat) shift; chat "$@"; exit ;;
  services|catalog) path=$1; shift ;;
  agent|designer) [ "$#" -ge 2 ] || { usage >&2; exit 2; }; segment "$2"; path="$1/$2"; shift 2 ;;
  workspace|service)
    [ "$#" -ge 3 ] || { usage >&2; exit 2; }
    segment "$2"; segment "$3"; path="${1}s/$2/$3"; shift 3 ;;
  *) usage >&2; exit 2 ;;
esac
[ "$#" -le 1 ] || { usage >&2; exit 2; }
if [ "$#" = 1 ]; then
  printf '%s' "$1"
elif [ -t 0 ]; then
  printf '{}'
else
  body=$(cat)
  [ -n "$body" ] || body='{}'
  printf '%s' "$body"
fi | api "$path"
printf '\n'
