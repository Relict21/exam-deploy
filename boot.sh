#!/usr/bin/env bash
# boot.sh — однострочник для Linux/macOS/WSL: скачать проект с GitHub и запустить мастер.
# Использование (в bash):
#   curl -fsSL https://raw.githubusercontent.com/<USER>/<REPO>/main/boot.sh | bash
#
# По умолчанию репозиторий EXAM-REPO — замените на свой (user/repo).
set -euo pipefail

REPO="${EXAM_REPO:-EXAM-REPO}"     # <-- например 'ivanov/exam-deploy'
BRANCH="${EXAM_BRANCH:-main}"
DEST="${EXAM_DEST:-$HOME/exam-deploy}"

if [ "$REPO" = "EXAM-REPO" ]; then
  echo "Укажите репозиторий: EXAM_REPO=user/exam-deploy" >&2
  exit 1
fi

URL="https://codeload.github.com/$REPO/zip/$BRANCH"
echo "Скачиваю $URL ..."
rm -rf "$DEST" /tmp/exam-deploy-extract
mkdir -p /tmp/exam-deploy-extract
curl -fsSL "$URL" -o /tmp/exam-deploy.zip
unzip -q /tmp/exam-deploy.zip -d /tmp/exam-deploy-extract
INNER=$(find /tmp/exam-deploy-extract -mindepth 1 -maxdepth 1 -type d | head -1)
mv "$INNER" "$DEST"
rm -rf /tmp/exam-deploy.zip /tmp/exam-deploy-extract

echo "Готово: $DEST"
cd "$DEST"
exec ./run.sh "$@"