#!/usr/bin/env bash
# ─────────────────────────────────────────────────────────────
# api.sh — 服务器端启动 API Server
#
# 用法:
#   bash scripts/deploy/api.sh
#
# 功能:
#   1. 关停旧的 api_server 进程（如果有）
#   2. 等待端口释放
#   3. 启动新的 API Server（后台运行）
#   4. 检查启动状态
#   5. HK e2e 提醒（不做定时：按「HK 相关文件是否改动」判定，只提示不阻断）
#
# 注意:
#   在 Mac 上传完向量库后，SSH 到服务器运行此脚本
# ─────────────────────────────────────────────────────────────

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "$0")/../.." && pwd)"
cd "$SCRIPT_DIR"

PORT="${PORT:-8765}"
LOG_FILE="${LOG_FILE:-${SCRIPT_DIR}/api_server.log}"
PID_FILE="${SCRIPT_DIR}/api_server.pid"
PYTHON="${SCRIPT_DIR}/.venv/bin/python"

# fastembed 默认把 ONNX 模型下到 $TMPDIR/fastembed_cache，重启机器 / 清 /tmp 就没了，
# 之后每次检索都报模型加载失败（2026-11-12 踩过）。固定到仓库内持久目录。
# PYTHONUNBUFFERED：默认 stdout 块缓冲，日志会揣在内存里不落盘。
export FASTEMBED_CACHE_PATH="${FASTEMBED_CACHE_PATH:-${SCRIPT_DIR}/.cache/fastembed}"
# fastembed 0.5.1（与 Mac 建库口径一致，CLS pooling）每次加载都会去 huggingface
# 问一次快照，服务器直连超时要卡 139s 才回落本地缓存。模型已在缓存里，离线即 2.6s。
export HF_HUB_OFFLINE="${HF_HUB_OFFLINE:-1}"
export PYTHONUNBUFFERED=1

echo "============================================"
echo "  🐈 Agent API Server 启动脚本"
echo "============================================"

# ── 1. 关停旧进程 ──
echo ""
echo "🔍 检查旧进程..."

# 优雅退出：SIGTERM 后轮询等待，最多等 GRACE_SECONDS 秒再 -9。
# aiohttp 收到 SIGTERM 会停接新连接并等在途请求跑完（web.run_app 默认
# shutdown_timeout=60s）。旧写法固定 sleep 2 就 -9，流式回答动辄 5~25s，
# 等于只要重启时有用户在收答案就必然被砍断（2026-11-26 复盘）。
# 没在途请求时进程立刻退，第一次轮询就返回，不拖慢正常重启。
GRACE_SECONDS="${GRACE_SECONDS:-30}"

wait_exit() {
    # $1=pid；等到进程退出返回 0，超时仍未退出返回 1
    local pid="$1" waited=0
    while kill -0 "$pid" 2>/dev/null; do
        if [ "$waited" -ge "$GRACE_SECONDS" ]; then
            return 1
        fi
        sleep 2
        waited=$((waited + 2))
    done
    return 0
}

# 方式 A: 通过 PID 文件
OLD_PID=""
if [ -f "$PID_FILE" ]; then
    OLD_PID=$(cat "$PID_FILE")
    if kill -0 "$OLD_PID" 2>/dev/null; then
        echo "  ⚙️ 发现旧进程 PID=${OLD_PID}，正在关停（最多等 ${GRACE_SECONDS}s 让在途请求跑完）..."
        kill "$OLD_PID" 2>/dev/null || true
        if ! wait_exit "$OLD_PID"; then
            echo "  ⚙️ ${GRACE_SECONDS}s 内未退出，强制终止..."
            kill -9 "$OLD_PID" 2>/dev/null || true
        fi
    fi
    rm -f "$PID_FILE"
fi

# 方式 B: 搜索 api_server.py 进程
# 方式 B: 端口占用兜底（不用 pgrep -f）
# 旧写法 `pgrep -f api_server.py` 会匹配任意命令行里带这串的进程（同事的 tail、
# 我的 exec 包装 shell 都被误杀过），还配 kill -9，破坏面太大。改成只看 8765 端口
# 到底被哪个 pid 占着，只动它。
PORT_PIDS=""
if command -v ss &>/dev/null; then
    PORT_PIDS=$(ss -ltnp 2>/dev/null | awk -v p=":${PORT}" '$4 ~ p"$"' | grep -oP 'pid=\K[0-9]+' | sort -u || true)
fi
for pid in $PORT_PIDS; do
    if [ "$pid" != "$OLD_PID" ] && [ "$pid" != "$$" ]; then
        echo "  ⚙️ 端口 ${PORT} 被 PID=${pid} 占用，关停（最多等 ${GRACE_SECONDS}s）..."
        kill "$pid" 2>/dev/null || true
        if ! wait_exit "$pid"; then
            echo "  ⚙️ ${GRACE_SECONDS}s 内未退出，强制终止 PID=${pid}..."
            kill -9 "$pid" 2>/dev/null || true
            sleep 1
        fi
    fi
done

# ── 2. 检查端口 ──
echo ""
echo "🔍 检查端口 ${PORT}..."
if command -v ss &>/dev/null; then
    if ss -tlnp | grep -q ":${PORT} "; then
        echo "  ⚠️  端口 ${PORT} 仍被占用，等待释放..."
        for i in 1 2 3 4 5; do
            sleep 1
            if ! ss -tlnp | grep -q ":${PORT} "; then
                echo "  ✅ 端口已释放"
                break
            fi
            if [ "$i" -eq 5 ]; then
                echo "  ❌ 端口 ${PORT} 无法释放！"
                echo "  请手动检查: fuser -k ${PORT}/tcp"
                exit 1
            fi
        done
    else
        echo "  ✅ 端口 ${PORT} 空闲"
    fi
elif command -v fuser &>/dev/null; then
    if fuser "${PORT}/tcp" &>/dev/null; then
        echo "  ⚠️  端口 ${PORT} 被占用，正在释放..."
        fuser -k "${PORT}/tcp" 2>/dev/null || true
        sleep 1
    else
        echo "  ✅ 端口 ${PORT} 空闲"
    fi
fi

# ── 3. 启动新进程 ──
echo ""
echo "🚀 启动 API Server..."

# 进程内日志轮转（api_server.setup_logging：8MB × 3），不再依赖重启时手工迁移。
# stdout/stderr 另存 .boot：启动阶段就挂掉（import 错误、端口占用）时看这个，
# 每次重启截断，所以它永远不会涨。
export GAMEGUIDE_LOG_FILE="${LOG_FILE}"
echo "  Python: ${PYTHON}"
echo "  脚本:   api_server.py"
echo "  端口:   ${PORT}"
echo "  日志:   ${LOG_FILE}"
echo "  模型缓存: ${FASTEMBED_CACHE_PATH}"
echo ""

nohup "${PYTHON}" api_server.py > "${LOG_FILE}.boot" 2>&1 &

NEW_PID=$!
echo "${NEW_PID}" > "${PID_FILE}"

# ── 4. 检查启动状态 ──
sleep 3
if kill -0 "${NEW_PID}" 2>/dev/null; then
    echo "✅ 启动成功！PID = ${NEW_PID}"
    echo ""
    echo "  状态: $(ps -o pid,etime,%mem,%cpu -p ${NEW_PID} --no-headers 2>/dev/null || echo '运行中')"
    echo "  日志: tail -F ${LOG_FILE}（超过 8MB 自动转 .1/.2/.3）"
    echo ""
    echo "  Caddy 反代: https://api.weirdsnap.top"
    echo ""
    echo "  测试:"
    echo "    curl http://localhost:${PORT}/api/status"
    echo "    curl http://localhost:${PORT}/api/quota"
    echo ""
    # ── 5. HK e2e 提醒（无定时任务；改了 HK 相关文件就提醒跑一次）──
    if [ -x "${SCRIPT_DIR}/scripts/eval/hk_e2e_gate.sh" ]; then
        GATE_OUT="$("${SCRIPT_DIR}/scripts/eval/hk_e2e_gate.sh" --dry-run 2>&1 | head -1 || true)"
        case "${GATE_OUT}" in
            *"跑："*)
                echo "  ⚠️  空洞骑士相关文件有改动，建议先跑一遍 e2e："
                echo "      bash scripts/eval/hk_e2e_gate.sh"
                echo "      （依据：scripts/eval/hk_e2e_gate.sh 的命中路径判定；不跑也不影响启动）"
                echo ""
                ;;
        esac
    fi
else
    echo "❌ 启动失败！请查看日志:"
    echo "   tail -50 ${LOG_FILE}"
    exit 1
fi
