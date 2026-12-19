#!/usr/bin/env bash
# ============================================================================
#  run_bg_goal.sh - фоновый автономный запуск цели (ночной страж / итерация агента).
#
#  Правила (.clinerules/security.md §3-§4):
#    * Kill Switch: файл .agent-stop в корне репозитория -> немедленная остановка,
#      причина дописывается в STATE.md (раздел "Журнал Kill Switch");
#    * жёсткий потолок итераций (по умолчанию 15);
#    * таймаут на итерацию через `timeout` (по умолчанию 15m);
#    * бюджет токенов (BG_TOKEN_BUDGET) - новые итерации не стартуют при исчерпании.
#
#  Использование:
#    scripts/run_bg_goal.sh "<цель>" -- <команда агента...>
#
#  Примеры:
#    # Codex CLI (неинтерактивный режим):
#    scripts/run_bg_goal.sh "ночной страж: docs drift + здоровье" -- \
#        codex exec --full-auto "Проверь docs/api_spec.md и CONTRACT.md против кода"
#
#    # Cline CLI:
#    scripts/run_bg_goal.sh "ночной страж: docs drift + здоровье" -- \
#        cline task "Проверь docs/api_spec.md и CONTRACT.md против кода"
#
#  Переменные окружения:
#    BG_MAX_ITERATIONS   потолок итераций (15)
#    BG_TIME_LIMIT       таймаут итерации в формате `timeout` (15m)
#    BG_TOKEN_BUDGET     бюджет токенов на запуск (400000)
#    BG_TOKENS_USED_FILE файл со счётчиком израсходованных токенов (опционально)
#    BG_STOP_FILE        путь к kill-switch (по умолчанию .agent-stop в корне)
#    BG_STATE_FILE       файл состояния (по умолчанию STATE.md в корне)
#
#  Коды выхода: 0 - цель выполнена или исчерпан потолок итераций;
#               2 - ошибка использования; 3 - остановлено по .agent-stop;
#               4 - исчерпан бюджет токенов.
# ============================================================================
set -euo pipefail

usage() {
  sed -n '2,32p' "$0"
  exit 2
}

[ "$#" -ge 1 ] || usage
GOAL="$1"
shift
[ "${1:-}" = "--" ] && shift
[ "$#" -ge 1 ] || usage
AGENT_CMD=("$@")

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "$SCRIPT_DIR/.." && pwd)"
cd "$REPO_ROOT"

MAX_ITERATIONS="${BG_MAX_ITERATIONS:-15}"
TIME_LIMIT="${BG_TIME_LIMIT:-15m}"
TOKEN_BUDGET="${BG_TOKEN_BUDGET:-400000}"
TOKENS_FILE="${BG_TOKENS_USED_FILE:-}"
STOP_FILE="${BG_STOP_FILE:-$REPO_ROOT/.agent-stop}"
STATE_FILE="${BG_STATE_FILE:-$REPO_ROOT/STATE.md}"

record_stop() {
  local reason="$1"
  local stamp
  stamp="$(date -u +%Y-%m-%dT%H:%M:%SZ)"
  printf '\n> Kill Switch (%s, итерация %s): фоновая цель «%s» остановлена.\n> Причина: %s\n' \
    "$stamp" "${iteration:-0}" "$GOAL" "$reason" >> "$STATE_FILE"
}

check_stop() {
  if [ -f "$STOP_FILE" ]; then
    local reason
    reason="$(head -n 3 "$STOP_FILE" | tr '\n' ' ' | cut -c1-200)"
    echo "STOP: обнаружен $STOP_FILE — $reason" >&2
    record_stop "$reason"
    exit 3
  fi
}

tokens_used() {
  if [ -n "$TOKENS_FILE" ] && [ -f "$TOKENS_FILE" ]; then
    tr -dc '0-9' < "$TOKENS_FILE" || true
  else
    echo 0
  fi
}

iteration=0
check_stop
echo "BG: цель=«$GOAL»; итераций<=$MAX_ITERATIONS; таймаут итерации=$TIME_LIMIT; бюджет токенов=$TOKEN_BUDGET"

while [ "$iteration" -lt "$MAX_ITERATIONS" ]; do
  check_stop
  iteration=$((iteration + 1))
  used="$(tokens_used)"
  used="${used:-0}"
  if [ "$used" -ge "$TOKEN_BUDGET" ]; then
    echo "STOP: бюджет токенов исчерпан ($used >= $TOKEN_BUDGET)" >&2
    record_stop "бюджет токенов исчерпан: $used >= $TOKEN_BUDGET"
    exit 4
  fi
  echo "BG: итерация $iteration/$MAX_ITERATIONS (токенов израсходовано: $used)"
  set +e
  timeout "$TIME_LIMIT" "${AGENT_CMD[@]}" "$GOAL"
  code=$?
  set -e
  if [ "$code" -eq 124 ] || [ "$code" -eq 137 ]; then
    echo "BG: итерация $iteration прервана по таймауту ($TIME_LIMIT)" >&2
  elif [ "$code" -ne 0 ]; then
    echo "BG: итерация $iteration завершилась с кодом $code" >&2
  else
    echo "BG: итерация $iteration завершена (exit 0)"
  fi
  check_stop
done

echo "BG: исчерпан потолок итераций ($MAX_ITERATIONS) — остановка по лимиту"
record_stop "исчерпан потолок итераций ($MAX_ITERATIONS)"
exit 0
