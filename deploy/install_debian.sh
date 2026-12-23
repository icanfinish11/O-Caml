#!/usr/bin/env bash
set -Eeuo pipefail

if [[ "${EUID}" -ne 0 ]]; then
  echo "请以 root 身份运行：sudo bash deploy/install_debian.sh" >&2
  exit 1
fi

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PROJECT_DIR="$(cd "${SCRIPT_DIR}/.." && pwd)"
APP_DIR="/srv/ocaml"
ENV_FILE="/etc/ocaml/ocaml.env"
SERVICE_USER="ocaml"

python3 - <<'PY'
import sys
if sys.version_info < (3, 13):
    raise SystemExit("需要 Python 3.13 或更高版本。")
PY

apt-get update
apt-get install -y --no-install-recommends python3 python3-venv python3-pip ca-certificates rsync curl

if command -v swapon >/dev/null 2>&1 && [[ -z "$(swapon --show --noheadings 2>/dev/null)" ]] && [[ ! -f /swapfile ]]; then
  AVAILABLE_MB="$(df -Pm / | awk 'NR==2 {print $4}')"
  if [[ "${AVAILABLE_MB}" -gt 6000 ]]; then
    fallocate -l 2G /swapfile || dd if=/dev/zero of=/swapfile bs=1M count=2048 status=none
    chmod 0600 /swapfile
    mkswap /swapfile >/dev/null
    swapon /swapfile
    grep -q '^/swapfile ' /etc/fstab || echo '/swapfile none swap sw 0 0' >> /etc/fstab
  fi
fi

if ! id -u "${SERVICE_USER}" >/dev/null 2>&1; then
  useradd --system --home-dir "${APP_DIR}" --shell /usr/sbin/nologin "${SERVICE_USER}"
fi

install -d -o "${SERVICE_USER}" -g "${SERVICE_USER}" \
  "${APP_DIR}" "${APP_DIR}/logs" "${APP_DIR}/backups" \
  "${APP_DIR}/private" "${APP_DIR}/staticfiles" "${APP_DIR}/media"

for directory in config workbench templates static deploy docs third_party; do
  install -d "${APP_DIR}/${directory}"
  rsync -a "${PROJECT_DIR}/${directory}/" "${APP_DIR}/${directory}/"
done
install -m 0644 "${PROJECT_DIR}/manage.py" "${APP_DIR}/manage.py"
install -m 0644 "${PROJECT_DIR}/gunicorn.conf.py" "${APP_DIR}/gunicorn.conf.py"
install -m 0644 "${PROJECT_DIR}/requirements.txt" "${APP_DIR}/requirements.txt"
install -m 0644 "${PROJECT_DIR}/README.md" "${APP_DIR}/README.md"
install -m 0644 "${PROJECT_DIR}/THIRD_PARTY_NOTICES.md" "${APP_DIR}/THIRD_PARTY_NOTICES.md"

install -d -m 0750 -o root -g "${SERVICE_USER}" /etc/ocaml
if [[ ! -f "${ENV_FILE}" ]]; then
  GENERATED_SECRET="$(python3 -c 'import secrets; print(secrets.token_urlsafe(50))')"
  cat >"${ENV_FILE}" <<EOF
DJANGO_SECRET_KEY=${GENERATED_SECRET}
DJANGO_DEBUG=false
DJANGO_ALLOWED_HOSTS=127.0.0.1,localhost
DJANGO_CSRF_TRUSTED_ORIGINS=
DJANGO_SECURE_COOKIES=false
DJANGO_SECURE_SSL_REDIRECT=false
DJANGO_SECURE_HSTS_SECONDS=0
DJANGO_SECURE_HSTS_INCLUDE_SUBDOMAINS=false
DJANGO_SECURE_HSTS_PRELOAD=false
DEEPSEEK_API_KEY=${DEEPSEEK_API_KEY:-}
DEEPSEEK_MODEL=deepseek-flash
DEEPSEEK_INPUT_COST_PER_M=0
DEEPSEEK_OUTPUT_COST_PER_M=0
GITHUB_TOKEN=${GITHUB_TOKEN:-}
YOUTUBE_API_KEY=${YOUTUBE_API_KEY:-}
QWEN_API_KEY=${QWEN_API_KEY:-}
RESEARCH_MAX_SOURCES=8
RESEARCH_FETCH_TIMEOUT=18
RESEARCH_LLM_TIMEOUT=75
RESEARCH_SOFT_COST_LIMIT=3.0
WHISPER_MODEL_PATH=${APP_DIR}/models/faster-whisper-base
YTDLP_COOKIES_FILE=
YTDLP_PROXY=
YTDLP_IMPERSONATE=chrome
VIDEO_MAX_DURATION_SECONDS=1800
VIDEO_MAX_DOWNLOAD_BYTES=262144000
VIDEO_DOWNLOAD_TIMEOUT=20
VIDEO_DOWNLOAD_MAX_ATTEMPTS=3
VIDEO_RETRY_BACKOFF_SECONDS=2
VIDEO_ASR_TIMEOUT_SECONDS=1200
VIDEO_OCR_TIMEOUT_SECONDS=900
VIDEO_OCR_MAX_FRAMES=16
VIDEO_ASR_CPU_THREADS=2
VIDEO_UPLOAD_MAX_BYTES=314572800
EOF
  chown root:"${SERVICE_USER}" "${ENV_FILE}"
  chmod 0640 "${ENV_FILE}"
fi

python3 -m venv "${APP_DIR}/.venv"
"${APP_DIR}/.venv/bin/python" -m pip install --upgrade pip
"${APP_DIR}/.venv/bin/pip" install --requirement "${APP_DIR}/requirements.txt"
chown -R "${SERVICE_USER}:${SERVICE_USER}" "${APP_DIR}"

runuser -u "${SERVICE_USER}" -- bash -lc \
  "cd '${APP_DIR}' && DJANGO_DEBUG=false .venv/bin/python manage.py migrate --noinput && DJANGO_DEBUG=false .venv/bin/python manage.py collectstatic --noinput"

if [[ ! -f "${APP_DIR}/models/faster-whisper-base/model.bin" ]]; then
  echo "提示：尚未安装 Whisper 模型。部署完成后请按 docs/OPERATIONS.md 上传到 ${APP_DIR}/models/faster-whisper-base。"
fi

install -m 0644 "${PROJECT_DIR}/deploy/ocaml-web.service" /etc/systemd/system/ocaml-web.service
install -m 0644 "${PROJECT_DIR}/deploy/ocaml-worker.service" /etc/systemd/system/ocaml-worker.service
install -m 0644 "${PROJECT_DIR}/deploy/ocaml-backup.service" /etc/systemd/system/ocaml-backup.service
install -m 0644 "${PROJECT_DIR}/deploy/ocaml-backup.timer" /etc/systemd/system/ocaml-backup.timer
systemctl daemon-reload
systemctl enable --now ocaml-web.service ocaml-worker.service ocaml-backup.timer
sleep 2
systemctl --no-pager --full status ocaml-web.service ocaml-worker.service || true
curl --fail --silent http://127.0.0.1:8000/healthz || true

cat <<EOF

O-Caml 已安装。

1. 配置模型密钥：
   sudo nano ${ENV_FILE}
   sudo systemctl restart ocaml-web ocaml-worker

2. 创建正式管理员：
   sudo runuser -u ${SERVICE_USER} -- bash -lc 'cd ${APP_DIR} && .venv/bin/python manage.py createsuperuser'

3. 在你自己的电脑建立 SSH 隧道：
   ssh -N -L 8765:127.0.0.1:8000 你的SSH用户名@服务器IP

4. 浏览器打开：
   http://127.0.0.1:8765/

说明：当前安装不开放 80/443/8000，只有 SSH 隧道能够访问，适合无域名、无备案的首期自用阶段。
EOF
