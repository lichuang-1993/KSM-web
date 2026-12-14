#!/bin/bash
set -euo pipefail

project_dir=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)
cd "$project_dir"

action=${1:-start}
if (( $# > 1 )) || [[ "$action" != start && "$action" != restart && "$action" != stop ]]; then
    printf '用法：%s [start|restart|stop]\n' "$0" >&2
    exit 2
fi

port=${KSM_WEB_PORT:-8863}
if [[ ! "$port" =~ ^[0-9]{1,5}$ ]] || (( 10#$port < 1 || 10#$port > 65535 )); then
    printf 'KSM_WEB_PORT 须为 1 到 65535 之间的端口号。\n' >&2
    exit 2
fi
port=$((10#$port))
export KSM_WEB_PORT=$port
origin="http://127.0.0.1:$port"

umask 077
run_dir="$project_dir/data/run"
mkdir -p -- "$run_dir"
lock_file="$run_dir/ksm-web-$port.lock"
if ! shlock -f "$lock_file" -p "$$"; then
    printf '端口 %s 的工作台正在执行启停操作，请稍后重试。\n' "$port" >&2
    exit 1
fi
trap 'rm -f -- "$lock_file"' EXIT
trap 'exit 130' INT
trap 'exit 143' TERM

listener_pids() {
    lsof -nP -t -iTCP:"$port" -sTCP:LISTEN 2>/dev/null || true
}

is_workbench() {
    local pid=$1 executable cmdline script_arg cwd script_dir
    local python_name='^[Pp]ython([0-9]+([.][0-9]+)*)?$'
    local python_command='^(.*/)?[Pp]ython([0-9]+([.][0-9]+)*)? (.+)$'
    [[ "$pid" =~ ^[1-9][0-9]*$ ]] || return 1
    executable=$(ps -ww -p "$pid" -o comm=) || return 1
    [[ "${executable##*/}" =~ $python_name ]] || return 1
    cmdline=$(ps -ww -p "$pid" -o command=) || return 1
    if [[ "$cmdline" == "$executable "* ]]; then
        script_arg=${cmdline#"$executable "}
    else
        [[ "$cmdline" =~ $python_command ]] || return 1
        script_arg=${BASH_REMATCH[4]}
    fi
    while [[ "$script_arg" =~ ^-[BIu]+[[:space:]] ]]; do
        script_arg=${script_arg#* }
    done
    [[ "${script_arg##*/}" == app.py ]] || return 1
    if [[ "$script_arg" != /* ]]; then
        cwd=$(lsof -a -p "$pid" -d cwd -Fn 2>/dev/null | sed -n 's/^n//p') || return 1
        [[ -n "$cwd" ]] || return 1
        script_arg="$cwd/$script_arg"
    fi
    script_dir=$(cd -- "${script_arg%/*}" 2>/dev/null && pwd -P) || return 1
    [[ "$script_dir" == "$project_dir" ]]
}

local_response() {
    curl -q --noproxy '*' -fsS --max-time 2 "$origin/$1" 2>/dev/null
}

workbench_health() {
    local response service_pattern='"service"[[:space:]]*:[[:space:]]*"ksm-web"'
    local missing_cli='"cli_version"[[:space:]]*:[[:space:]]*null'
    response=$(local_response api/health) || return 1
    [[ "$response" =~ $service_pattern ]] || return 1
    if [[ "$response" =~ $missing_cli ]]; then
        printf '工作台已响应，但 CLI 不可用。请检查 KSM_CLI_PATH。\n' >&2
    fi
}

stop_workbench() {
    local pid=$1 status attempt process_state
    local idle_pattern='"busy"[[:space:]]*:[[:space:]]*false[[:space:]]*[,}]'
    if ! status=$(local_response api/session); then
        printf '无法核对端口 %s 的工作台状态。\n' "$port" >&2
        return 1
    fi
    if [[ ! "$status" =~ $idle_pattern ]]; then
        printf '工作台正在执行 CLI 操作，请等待操作结束后再启停。\n' >&2
        return 1
    fi
    if [[ "$(listener_pids)" != "$pid" ]] || ! is_workbench "$pid"; then
        printf '工作台监听进程已变化，请重新执行。\n' >&2
        return 1
    fi
    if ! kill -s TERM "$pid" 2>/dev/null; then
        printf '无法停止工作台进程 %s。\n' "$pid" >&2
        return 1
    fi
    for ((attempt = 0; attempt < 40; attempt++)); do
        process_state=$(ps -p "$pid" -o state= 2>/dev/null || true)
        if [[ -z "$process_state" || "$process_state" == Z* ]]; then
            printf '已停止云客服工作台（端口 %s）。\n' "$port"
            return 0
        fi
        sleep 0.25
    done
    printf '工作台进程 %s 未能在时限内退出。\n' "$pid" >&2
    return 1
}

pid=$(listener_pids)
if [[ -n "$pid" ]] && ! is_workbench "$pid"; then
    printf '端口 %s 已由其他进程监听。\n' "$port" >&2
    exit 1
fi
if [[ "$action" == stop ]]; then
    if [[ -n "$pid" ]]; then
        stop_workbench "$pid"
    else
        printf '云客服工作台在端口 %s 未运行。\n' "$port"
    fi
    exit 0
fi
if [[ "$action" == start && -n "$pid" ]]; then
    if ! workbench_health; then
        printf '端口 %s 的工作台尚未通过健康检查。\n' "$port" >&2
        exit 1
    fi
    printf '云客服工作台已运行 %s/\n' "$origin"
    exit 0
fi

python="$project_dir/.venv/bin/python"
if [[ ! -x "$python" ]]; then
    python3 -m venv "$project_dir/.venv"
fi
if ! "$python" -I -c 'import sys; sys.exit(sys.version_info < (3, 11))'; then
    printf '工作台虚拟环境需要 Python 3.11 或更新版本。\n' >&2
    exit 1
fi
command -v screen >/dev/null || { printf '后台启动工作台需要 screen。\n' >&2; exit 1; }

log_file="$run_dir/ksm-web-$port.log"
: >>"$log_file"
if [[ -n "$pid" ]]; then
    stop_workbench "$pid"
fi

session="ksm-web-$port-$$"
if ! screen -dmS "$session" /bin/bash -c 'exec "$1" -B -u "$2" >>"$3" 2>&1' ksm-web "$python" "$project_dir/app.py" "$log_file"; then
    printf '无法启动工作台后台会话，请查看 %s。\n' "$log_file" >&2
    exit 1
fi

for ((attempt = 0; attempt < 40; attempt++)); do
    if is_workbench "$(listener_pids)" && workbench_health; then
        printf '云客服工作台已在后台启动 %s/\n' "$origin"
        printf '启动日志 %s\n' "$log_file"
        exit 0
    fi
    sleep 0.25
done

screen -S "$session" -X quit >/dev/null 2>&1 || true
printf '工作台启动未通过健康检查，请查看 %s。\n' "$log_file" >&2
exit 1
