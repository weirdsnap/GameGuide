#!/usr/bin/env bash
# ─────────────────────────────────────────────────────────────
# vectorstores.sh — 将 Mac 本地构建的运行产物同步到服务器
#
# 用法:
#   bash scripts/deploy/vectorstores.sh [选项] [全部|游戏名...]
#
# 默认只传向量库；数据库和实体索引可按需叠加。
# 向量库带 manifest.json 时，切换前会在服务器侧核对 size/sha256（拒绝传坏的库上线）。
#   --db             同时传 SQLite 数据库
#   --entities       同时传 entities.txt 和全局 entities_vec.npz
#   --all-assets     同时传向量库、数据库、实体索引
#   --vectors-only   只传向量库（默认）
#   --dry-run        只显示将传输的资源，不建立 SSH
#
# 示例:
#   bash scripts/deploy/vectorstores.sh
#   bash scripts/deploy/vectorstores.sh hollow_knight
#   bash scripts/deploy/vectorstores.sh --db --entities mhw silksong
#   bash scripts/deploy/vectorstores.sh --all-assets --dry-run all
# ─────────────────────────────────────────────────────────────

set -euo pipefail

SERVER="snap@114.132.189.56"
REMOTE_ROOT="/data/learning/agent"

PROJECT_ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
GAMES=($(python3 -c "
import sys
sys.path.insert(0, '$PROJECT_ROOT/src')
from rag_agent.game_registry import GAME_KEYS
print(' '.join(GAME_KEYS))
"))

TRANSFER_VECTORS=1
TRANSFER_DB=0
TRANSFER_ENTITIES=0
DRY_RUN=0
TARGETS=()

usage() {
    sed -n '1,28p' "$0"
}

while [ $# -gt 0 ]; do
    case "$1" in
        --db)
            TRANSFER_DB=1
            shift
            ;;
        --entities)
            TRANSFER_ENTITIES=1
            shift
            ;;
        --all-assets)
            TRANSFER_VECTORS=1
            TRANSFER_DB=1
            TRANSFER_ENTITIES=1
            shift
            ;;
        --vectors-only)
            TRANSFER_VECTORS=1
            TRANSFER_DB=0
            TRANSFER_ENTITIES=0
            shift
            ;;
        --dry-run)
            DRY_RUN=1
            shift
            ;;
        -h|--help)
            usage
            exit 0
            ;;
        *)
            TARGETS+=("$1")
            shift
            ;;
    esac
done

if [ ${#TARGETS[@]} -eq 0 ] || [ "${TARGETS[*]}" = "all" ]; then
    TARGETS=("${GAMES[@]}")
fi

# 校验游戏名
for game in "${TARGETS[@]}"; do
    if [[ ! " ${GAMES[*]} " =~ " ${game} " ]]; then
        echo "❌ 未知游戏: ${game}" >&2
        echo "可用游戏: ${GAMES[*]}" >&2
        exit 2
    fi
done

get_db_path() {
    python3 - "${PROJECT_ROOT}" "$1" <<'PY'
import sys
from pathlib import Path
root, game = sys.argv[1:]
sys.path.insert(0, str(Path(root) / "src"))
from rag_agent.game_registry import GAME_DB_MAPPING
print(GAME_DB_MAPPING[game])
PY
}

TS="$(date +%Y%m%d-%H%M%S)-$$"
SOCKET="/tmp/deploy_assets_${USER}_$$"

cleanup() {
    ssh -S "${SOCKET}" -O exit "${SERVER}" 2>/dev/null || true
    rm -f "${SOCKET}"
}
trap cleanup EXIT

if [ "${DRY_RUN}" -eq 1 ]; then
    echo "===== DRY RUN ====="
    for game in "${TARGETS[@]}"; do
        echo "[${game}]"
        [ "${TRANSFER_VECTORS}" -eq 1 ] && echo "  vectorstore: games/${game}/vectorstore"
        if [ "${TRANSFER_DB}" -eq 1 ]; then
            db_path="$(get_db_path "${game}")"
            db_rel="${db_path#${PROJECT_ROOT}/}"
            echo "  database: ${db_rel}"
        fi
        [ "${TRANSFER_ENTITIES}" -eq 1 ] && echo "  entities: games/${game}/data/entities.txt"
    done
    [ "${TRANSFER_ENTITIES}" -eq 1 ] && echo "[全局] entities: data/entities_vec.npz"
    exit 0
fi

# 建立 SSH 主连接（只需一次密码）
SOCKET_MODE="-M -S"
echo "============================================"
echo "  部署运行产物 → ${SERVER}"
echo "============================================"
echo ""
echo "🔐 建立 SSH 持久连接（只需输一次密码）..."
ssh -M -S "${SOCKET}" -o ControlPersist=yes "${SERVER}" "echo '  ✅ 连接成功'"

echo ""
echo "📤 开始传输..."
echo ""

for game in "${TARGETS[@]}"; do
    echo "[${game}]"

    if [ "${TRANSFER_VECTORS}" -eq 1 ]; then
        src="${PROJECT_ROOT}/games/${game}/vectorstore"
        if [ ! -d "${src}" ] || [ ! -f "${src}/index.faiss" ]; then
            echo "  ⚠️  SKIP 向量库: 缺少 games/${game}/vectorstore/index.faiss"
        else
            incoming="${REMOTE_ROOT}/games/${game}/vectorstore.incoming-${TS}"
            remote_dir="${REMOTE_ROOT}/games/${game}"
            ssh -S "${SOCKET}" "${SERVER}" "mkdir -p '${remote_dir}'"
            scp -o ControlPath="${SOCKET}" -rC "${src}" "${SERVER}:${incoming}"
            # 完整性校验（docs/BUILD_MANIFEST.md）：有 manifest 就严格核对
            # size/sha256，不符拒绝切换；没有（旧版构建）警告放行，建议尽快重建
            if [ -f "${src}/manifest.json" ]; then
                echo "  🔍 校验 manifest..."
                if ! ssh -S "${SOCKET}" "${SERVER}" \
                    "python3 - '${REMOTE_ROOT}' '${incoming}'" <<'PY'
import sys
root, target = sys.argv[1:3]
sys.path.insert(0, root + "/src")
from rag_agent.build_manifest import verify_manifest
problems = verify_manifest(target)
for p in problems:
    print("    ❌ " + p, flush=True)
sys.exit(1 if problems else 0)
PY
                then
                    echo "  ❌ 校验失败，未切换：incoming 目录留在服务器上待排查" >&2
                    exit 1
                fi
            else
                echo "  ⚠️  本地无 manifest.json（旧版构建），跳过完整性校验，建议重建"
            fi
            ssh -S "${SOCKET}" "${SERVER}" \
              "set -e; cd '${remote_dir}'; rm -rf 'vectorstore.bak-${TS}'; [ ! -d vectorstore ] || mv vectorstore 'vectorstore.bak-${TS}'; mv 'vectorstore.incoming-${TS}' vectorstore"
            echo "  ✅ 向量库已原子替换"
        fi
    fi

    if [ "${TRANSFER_DB}" -eq 1 ]; then
        db_path="$(get_db_path "${game}")"
        if [ ! -f "${db_path}" ]; then
            echo "  ⚠️  SKIP 数据库: ${db_path#${PROJECT_ROOT}/} 不存在"
        else
            db_rel="${db_path#${PROJECT_ROOT}/}"
            remote_db="${REMOTE_ROOT}/${db_rel}"
            remote_db_dir="$(dirname "${remote_db}")"
            incoming="${remote_db}.incoming-${TS}"
            ssh -S "${SOCKET}" "${SERVER}" "mkdir -p '${remote_db_dir}'"
            scp -o ControlPath="${SOCKET}" -C "${db_path}" "${SERVER}:${incoming}"
            ssh -S "${SOCKET}" "${SERVER}" \
              "set -e; [ ! -f '${remote_db}' ] || mv '${remote_db}' '${remote_db}.bak-${TS}'; mv '${incoming}' '${remote_db}'"
            echo "  ✅ 数据库已替换: ${db_rel}"
        fi
    fi

    if [ "${TRANSFER_ENTITIES}" -eq 1 ]; then
        entities="${PROJECT_ROOT}/games/${game}/data/entities.txt"
        if [ -f "${entities}" ]; then
            remote="${REMOTE_ROOT}/games/${game}/data/entities.txt"
            ssh -S "${SOCKET}" "${SERVER}" "mkdir -p '${REMOTE_ROOT}/games/${game}/data'"
            scp -o ControlPath="${SOCKET}" -C "${entities}" "${SERVER}:${remote}.incoming-${TS}"
            ssh -S "${SOCKET}" "${SERVER}" "mv '${remote}.incoming-${TS}' '${remote}'"
            echo "  ✅ 实体索引已更新: ${entities#${PROJECT_ROOT}/}"
        else
            echo "  ⚠️  SKIP 实体索引: ${entities#${PROJECT_ROOT}/} 不存在"
        fi
    fi

done

if [ "${TRANSFER_ENTITIES}" -eq 1 ]; then
    entities_vec="${PROJECT_ROOT}/data/entities_vec.npz"
    if [ -f "${entities_vec}" ]; then
        remote="${REMOTE_ROOT}/data/entities_vec.npz"
        ssh -S "${SOCKET}" "${SERVER}" "mkdir -p '${REMOTE_ROOT}/data'"
        scp -o ControlPath="${SOCKET}" -C "${entities_vec}" "${SERVER}:${remote}.incoming-${TS}"
        ssh -S "${SOCKET}" "${SERVER}" "mv '${remote}.incoming-${TS}' '${remote}'"
        echo "[全局] ✅ 实体向量已更新: data/entities_vec.npz"
    else
        echo "[全局] ⚠️  SKIP 实体向量: data/entities_vec.npz 不存在"
    fi
fi

echo ""
echo "===== 全部完成 ====="
echo "下一步（服务器 agent）：git pull 后重启 API"
echo "  bash scripts/deploy/api.sh"
