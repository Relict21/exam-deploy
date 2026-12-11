#!/usr/bin/env bash
# Единая точка входа для Linux/macOS/WSL/Git-Bash.
# Примеры:
#   ./run.sh                              # мастер настройки (рекомендуется)
#   ./run.sh -c config/variant1.json      # запуск по готовому конфигу
#   ./run.sh -c config/variant1.json --only net,vlan
#   ./run.sh -c config/variant4.json --dry-run
set -euo pipefail
cd "$(dirname "$0")"

PY="${PYTHON:-}"
if [ -z "$PY" ]; then
  for c in python3 python py; do
    if command -v "$c" >/dev/null 2>&1; then PY="$c"; break; fi
  done
fi
if [ -z "$PY" ]; then
  echo "Не найден python3. Установите Python 3.8+ и повторите." >&2
  exit 127
fi

# paramiko не обязателен, но сильно упрощает SSH с паролями
if ! "$PY" -c "import paramiko" >/dev/null 2>&1; then
  echo "[i] paramiko не установлен — будет использован ssh/plink CLI."
  echo "    Установить: $PY -m pip install paramiko"
fi

exec "$PY" exam.py "$@"