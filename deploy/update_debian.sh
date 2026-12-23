#!/usr/bin/env bash
set -Eeuo pipefail

if [[ "${EUID}" -ne 0 ]]; then
  echo "请以 root 身份运行：sudo bash deploy/update_debian.sh" >&2
  exit 1
fi

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PROJECT_DIR="$(cd "${SCRIPT_DIR}/.." && pwd)"
APP_DIR="/srv/ocaml"
SERVICE_USER="ocaml"

for directory in config workbench templates static deploy docs third_party; do
  install -d "${APP_DIR}/${directory}"
  rsync -a "${PROJECT_DIR}/${directory}/" "${APP_DIR}/${directory}/"
done
install -m 0644 "${PROJECT_DIR}/manage.py" "${APP_DIR}/manage.py"
install -m 0644 "${PROJECT_DIR}/gunicorn.conf.py" "${APP_DIR}/gunicorn.conf.py"
install -m 0644 "${PROJECT_DIR}/requirements.txt" "${APP_DIR}/requirements.txt"
install -m 0644 "${PROJECT_DIR}/README.md" "${APP_DIR}/README.md"
install -m 0644 "${PROJECT_DIR}/THIRD_PARTY_NOTICES.md" "${APP_DIR}/THIRD_PARTY_NOTICES.md"

"${APP_DIR}/.venv/bin/pip" install --requirement "${APP_DIR}/requirements.txt"
chown -R "${SERVICE_USER}:${SERVICE_USER}" "${APP_DIR}"

runuser -u "${SERVICE_USER}" -- bash -lc \
  "cd '${APP_DIR}' && DJANGO_DEBUG=false .venv/bin/python manage.py migrate --noinput && DJANGO_DEBUG=false .venv/bin/python manage.py collectstatic --noinput"
systemctl restart ocaml-web.service ocaml-worker.service
sleep 2
systemctl --no-pager --full status ocaml-web.service ocaml-worker.service || true
curl --fail --silent http://127.0.0.1:8000/healthz || true

echo "更新完成；数据库、备份、私有文件和环境配置均保留。"
