#!/usr/bin/env bash
# 面试交互演示：每按一次回车调一个接口，高亮状态码并格式化 JSON。
# 用法：先在另一个终端 `make demo-reset && make dev`，再运行 ./demo.sh
#   API=http://host:port/api/v1 ./demo.sh   换后端地址
#   NO_PAUSE=1 ./demo.sh                     不等回车，一口气跑完（自检用）
set -u

API="${API:-http://localhost:8000/api/v1}"
BASE="${API%/api/v1}"
NO_PAUSE="${NO_PAUSE:-}"

GREEN='\033[0;32m'
YELLOW='\033[1;33m'
RED='\033[0;31m'
CYAN='\033[0;36m'
BOLD='\033[1m'
NC='\033[0m'

LAST_BODY=""

pause() {
  echo -e "\n${YELLOW}👉 按 [Enter] 执行：$1${NC}"
  [ -n "${NO_PAUSE}" ] || read -r
}

call_api() {
  local method=$1 url=$2 data=${3:-} raw code body
  if [ -n "${data}" ]; then
    echo -e "${CYAN}\$ curl -X ${method} ${url} -d '${data}'${NC}"
    raw=$(curl -s -w "\n%{http_code}" -X "${method}" "${url}" \
      -H "Content-Type: application/json" -d "${data}")
  else
    echo -e "${CYAN}\$ curl -X ${method} ${url}${NC}"
    raw=$(curl -s -w "\n%{http_code}" -X "${method}" "${url}")
  fi
  code=$(echo "${raw}" | tail -n1)
  body=$(echo "${raw}" | sed '$d')
  if [[ "${code}" =~ ^2 ]]; then
    echo -e "HTTP 状态码: ${GREEN}${BOLD}${code}${NC}"
  else
    echo -e "HTTP 状态码: ${RED}${BOLD}${code}${NC}"
  fi
  echo "${body}" | python3 -m json.tool --no-ensure-ascii 2>/dev/null || echo "${body}"
  LAST_BODY="${body}"
}

json_id() {
  echo "${LAST_BODY}" | python3 -c 'import sys, json; print(json.load(sys.stdin).get("id", ""))' 2>/dev/null
}

# 只打印任务的 名称 / 状态 / 节点 / 排队原因，方便一眼看清
read -r -d '' SHOW_TASKS_PY <<'PY'
import sys, json
d = json.load(sys.stdin)
for t in (d if isinstance(d, list) else d.get("items", [])):
    print(f"  {t['name']:<4} {t['gpus']}卡  {t['status']:<10} node={t.get('node') or '-':<7} {t.get('reason') or ''}")
PY

show_tasks() {
  echo -e "${CYAN}\$ curl ${API}/tasks${NC}"
  curl -s "${API}/tasks" | python3 -c "${SHOW_TASKS_PY}"
}

if ! curl -sf "${BASE}/healthz" >/dev/null; then
  echo -e "${RED}❌ 未检测到后端服务（${BASE}），请先在另一个终端运行 make dev${NC}"
  exit 1
fi

existing=$(curl -s "${API}/tasks" | python3 -c 'import sys, json; d = json.load(sys.stdin); print(len(d if isinstance(d, list) else d.get("items", [])))' 2>/dev/null || echo 0)
if [ "${existing:-0}" != "0" ]; then
  echo -e "${YELLOW}⚠ 后端里已有 ${existing} 个任务，演示结果会和预期不同。建议先 Ctrl-C 停掉 make dev，再 make demo-reset && make dev。${NC}"
fi

echo -e "${BOLD}🚀 迷你智算平台：面试交互演示${NC}"
echo "浏览器打开 http://localhost:5173，边按回车边对照页面讲。"

pause "1/8 提交任务 a（4 卡，预期放到 node-a，RUNNING）"
call_api POST "${API}/tasks" '{"name":"a","gpus":4}'
TASK_A_ID=$(json_id)
if [ -z "${TASK_A_ID}" ]; then
  read -rp "没解析到任务 a 的 ID，请手动输入: " TASK_A_ID
else
  echo -e "${GREEN}✔ 任务 a 的 ID: ${BOLD}${TASK_A_ID}${NC}"
fi

pause "2/8 提交任务 b（2 卡，预期放到 node-b，6 张卡全部占满）"
call_api POST "${API}/tasks" '{"name":"b","gpus":2}'

pause "3/8 提交任务 c（1 卡，集群满了，预期 QUEUED 并给出排队原因）"
call_api POST "${API}/tasks" '{"name":"c","gpus":1}'

pause "4/8 完成任务 a（释放 node-a 的 4 卡）"
call_api POST "${API}/tasks/${TASK_A_ID}/complete"

pause "5/8 再看一眼任务列表（预期 c 已经自动变成 RUNNING）"
show_tasks

pause "6/8 重复完成任务 a（状态机拒绝，预期 409，卡的用量不变）"
call_api POST "${API}/tasks/${TASK_A_ID}/complete"

pause "7/8 提交任务 d（5 卡 > 最大单机 4 卡，永远放不下，预期 422 problem+json）"
call_api POST "${API}/tasks" '{"name":"d","gpus":5}'

pause "8/8 查询 /nodes（每台机器每张卡被谁占着，和页面上的卡位图对照）"
call_api GET "${API}/nodes"

echo -e "\n${GREEN}${BOLD}✅ 演示完毕。接口文档：${BASE}/docs${NC}"
