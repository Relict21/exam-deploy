#!/usr/bin/env bash
# publish.sh — публикация проекта на GitHub одной командой (Linux/macOS/WSL).
#
#   ./publish.sh                        # приватный репозиторий с именем папки
#   REPO=user/exam-deploy ./publish.sh  # свой slug
#   PUBLIC=1 ./publish.sh              # публичный репозиторий
#
# Делает то же, что publish.ps1: ставит git (если можно), коммитит,
# создаёт репозиторий через gh CLI или печатает команды для ручного создания.
set -euo pipefail
cd "$(dirname "$0")"

REPO="${REPO:-$(basename "$PWD")}"
PUBLIC="${PUBLIC:-0}"
DESC="${DESC:-exam-deploy: задания ИРПО (4 варианта), запуск одной командой}"

if ! command -v git >/dev/null 2>&1; then
  echo "git не найден. Установите (apt install git / brew install git) и повторите."
  exit 127
fi

git config --local user.name  >/dev/null 2>&1 || true
if [ -z "$(git config --local user.name || true)" ]; then
  read -r -p "Имя для коммитов: " GIT_NAME
  read -r -p "Email для коммитов: " GIT_EMAIL
  git config --local user.name "$GIT_NAME"
  git config --local user.email "$GIT_EMAIL"
fi

[ -d .git ] || git init -b main
git add -A
if [ -n "$(git status --porcelain)" ]; then
  git commit -m "exam-deploy: 4 варианта ИРПО, запуск одной командой"
fi

git remote remove origin 2>/dev/null || true

if command -v gh >/dev/null 2>&1 && gh auth status >/dev/null 2>&1; then
  vis="--private"; [ "$PUBLIC" = "1" ] && vis="--public"
  # gh repo create с push
  gh repo create "$REPO" $vis --source . --remote origin --push --description "$DESC"
  echo "Готово: $REPO создан и запушен."
  exit 0
fi

cat <<EOF

Коммит готов. Осталось создать репозиторий:
  1) https://github.com/new -> имя '$REPO'
  2) затем:
       git remote add origin https://github.com/<ВАШ_ЛОГИН>/$REPO.git
       git push -u origin main
EOF