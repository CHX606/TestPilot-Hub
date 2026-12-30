#!/usr/bin/env bash
# 一条命令部署：bash deploy/start.sh
# 第一次运行会问几个问题并生成配置 deploy/.env；以后再运行就是更新并重启，数据都保留。
set -euo pipefail
cd "$(dirname "$0")"
export MSYS_NO_PATHCONV=1

say() { printf '\n\033[1m%s\033[0m\n' "$*"; }
die() { printf '\n出错了：%s\n' "$*" >&2; exit 1; }
# 不用 source：配置里的值可能带空格、$ 等符号
get() { sed -n "s/^$1=//p" .env 2>/dev/null | tail -n 1; }
secret() { head -c 256 /dev/urandom | LC_ALL=C tr -dc 'A-Za-z0-9' | head -c "$1"; }

command -v docker >/dev/null || die "没有找到 Docker。Linux 上可以按 https://docs.docker.com/engine/install/ 安装"
docker info >/dev/null 2>&1 || die "Docker 没有运行，或者当前用户没有权限（试试 sudo bash deploy/start.sh）"
docker compose version >/dev/null 2>&1 || die "缺少 docker compose，请安装 Docker Compose 插件"

# 没有终端（自动化脚本）时不提问，直接用同名环境变量
ask() { # 变量名 提示 默认值 [密]
  local value="${!1:-}"
  if [ -z "$value" ] && [ -t 0 ]; then
    if [ "${4:-}" ]; then read -r -s -p "$2：" value; echo; else read -r -p "$2${3:+（直接回车用 $3）}：" value; fi
  fi
  printf -v "$1" '%s' "${value:-$3}"
}

mkdir -p models
if [ ! -f .env ]; then
  say "第一次部署，先填几项配置（以后可以改 deploy/.env）"
  ask BASE_URL "大模型接口地址，例如 https://api.example.com/v1" ""
  ask API_KEY "大模型的密钥（输入时不显示）" "" 密
  ask MODEL "模型名称" ""
  ask DOMAIN "域名，例如 test.example.com；没有就留空，用 IP 访问" ""
  [ "$BASE_URL" ] && [ "$API_KEY" ] && [ "$MODEL" ] || die "大模型的地址、密钥和名称都要填"
  case "$DOMAIN" in *[!A-Za-z0-9.-]*) die "域名只填 test.example.com 这样的部分，不要带 https:// 或路径" ;; esac
  umask 077 # 里面有密钥，只有自己能读
  {
    echo "# 由 start.sh 生成。改完重新运行 bash deploy/start.sh 生效。"
    echo "BASE_URL=$BASE_URL"
    echo "API_KEY=$API_KEY"
    echo "MODEL=$MODEL"
    echo "SITE_ADDRESS=${DOMAIN:-:80}"
    echo "HTTP_PORT=${HTTP_PORT:-80}"
    echo "HTTPS_PORT=${HTTPS_PORT:-443}"
    [ -z "$DOMAIN" ] || echo "TESTPILOT_COOKIE_SECURE=1"
    # 精排模型不随代码分发：没有放就关掉，检索照常能用，只是没那么准（启用办法见 README）
    [ -d models/bge-reranker-v2-m3-onnx ] && echo "RERANKER_BACKEND=onnx" || echo "RERANKER_BACKEND=off"
    # 国内网络慢时填镜像地址
    echo "PIP_INDEX_URL=${PIP_INDEX_URL:-https://pypi.org/simple}"
    echo "TORCH_INDEX_URL=${TORCH_INDEX_URL:-https://download.pytorch.org/whl/cpu}"
    echo "NPM_REGISTRY=${NPM_REGISTRY:-https://registry.npmjs.org}"
  } > .env.tmp
  mv .env.tmp .env
fi

say "1/3 打包（第一次要下载依赖和浏览器，大约十几分钟）"
docker compose build app web

say "2/3 启动检索、排队和后端"
docker compose up -d --wait --wait-timeout 180 opensearch redis || { docker compose logs --tail 40 opensearch redis; die "检索或排队服务没有启动成功，原因见上面的日志"; }
# 防火墙拦住容器之间的通信时，后端只会报一长串连接超时，看不出原因：先单独查一下
docker compose run --rm --no-deps -T app python -c 'import socket; socket.create_connection(("redis", 6379), 10); socket.create_connection(("opensearch", 9200), 10)' >/dev/null 2>&1 </dev/null ||
  die "后端连不上检索或排队服务：多半是这台机器的防火墙拦住了容器之间的通信，处理办法见 deploy/README.md 的“常见问题”"
docker compose up -d --wait --wait-timeout 180 app || { docker compose logs --tail 40 app; die "后端没有启动成功，原因见上面的日志"; }

# 建好管理员再对外开放；第一次顺便导入演示资料
export ADMIN_USER="${ADMIN_USER:-admin}" ADMIN_PASSWORD="${ADMIN_PASSWORD:-$(secret 16)}"
made=$(docker compose exec -T -e ADMIN_USER -e ADMIN_PASSWORD app python - <<'PY'
import os
from back.core.auth import HubAuth
from back.core.paths import PROJECT_ROOT

auth = HubAuth(PROJECT_ROOT / "data" / "testpilot.db")
if not auth.list_users():
    from back.knowledge.retrieval.rd_retriever import TestKnowledgeService

    TestKnowledgeService().ingest_default_bundle()
    auth.upsert_user(os.environ["ADMIN_USER"], "管理员", "lead")
    auth.set_password(os.environ["ADMIN_USER"], os.environ["ADMIN_PASSWORD"])
    print("yes")
PY
)

say "3/3 开放网页"
docker compose up -d --wait --wait-timeout 120 demo web

site=$(get SITE_ADDRESS) port=$(get HTTP_PORT)
if [ "$site" = ":80" ]; then url="http://服务器的IP$([ "$port" = 80 ] || echo ":$port")"; else url="https://$site"; fi
say "部署好了：$url"
if [ "${made##*$'\n'}" = yes ]; then
  echo "管理员账号：$ADMIN_USER"
  echo "初始密码：$ADMIN_PASSWORD"
  echo "只显示这一次，请马上记下来，登录后点右上角头像，在“账号设置”里改掉。"
fi
[ "$site" != ":80" ] || echo "注意：没有配置域名，网页没有加密，密码会明文传输，只适合内网或临时试用。"
echo "数据没有自动备份，备份办法见 deploy/README.md。"
