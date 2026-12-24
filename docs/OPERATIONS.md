# O-Caml 开发与部署手册

## 最快部署方式（当前无域名阶段）

服务器只需开放 SSH。Web 与 Worker 都绑定服务器本机，通过 SSH 隧道访问，不把登录页、管理端或 API 直接暴露到公网。

在本机 Windows 上传部署包（把用户名和服务器 IP 换成实际值）：

```powershell
scp dist\O-Caml-deploy.zip 你的SSH用户名@服务器IP:/tmp/O-Caml-deploy.zip
ssh 你的SSH用户名@服务器IP
```

登录 Debian 后执行：

```bash
sudo apt-get update
sudo apt-get install -y unzip rsync
rm -rf /tmp/O-Caml-deploy
mkdir -p /tmp/O-Caml-deploy
unzip /tmp/O-Caml-deploy.zip -d /tmp/O-Caml-deploy
cd /tmp/O-Caml-deploy/O-Caml
sudo bash deploy/install_debian.sh
```

然后配置密钥并创建正式管理员：

```bash
sudo nano /etc/ocaml/ocaml.env
sudo systemctl restart ocaml-web ocaml-worker
sudo runuser -u ocaml -- bash -lc 'cd /srv/ocaml && .venv/bin/python manage.py createsuperuser'
```

在需要填写的变量中，至少配置：

```text
DEEPSEEK_API_KEY=...
GITHUB_TOKEN=...
```

每次使用时，在你自己的 Windows 电脑打开 PowerShell 建立隧道：

```powershell
ssh -N -L 8765:127.0.0.1:8000 你的SSH用户名@服务器IP
```

隧道保持运行后，在本机浏览器打开：

```text
http://127.0.0.1:8765/
```

这种方式不需要开放 80、443 或 8000 端口，也不需要域名与备案。登录信息在 SSH 加密隧道中传输。

后续更新版本时，把新部署包上传并解压到另一个目录，执行：

```bash
cd /tmp/O-Caml-deploy/O-Caml
sudo bash deploy/update_debian.sh
```

更新脚本不会删除 `/srv/ocaml/db.sqlite3`、`backups/`、`private/` 或 `/etc/ocaml/ocaml.env`。

## 本地开发

环境要求：Python 3.13+、`uv`。

```powershell
uv sync
Copy-Item .env.example .env
uv run python manage.py migrate
uv run python manage.py createsuperuser
```

开两个终端：

```powershell
uv run python manage.py runserver
```

```powershell
uv run python manage.py run_research_worker --poll 2
```

访问 `http://127.0.0.1:8000/`。用户注册默认关闭；登录管理员后，在运营台生成邀请码，或执行：

```powershell
uv run python manage.py create_invite --note "local" --uses 1 --days 14
```

测试：

```powershell
uv run python manage.py test workbench.tests -v 2
uv run python manage.py check
```

## 环境变量

密钥只放在 `.env` 或服务器的 `/etc/ocaml/ocaml.env`，不得提交仓库：

- `DJANGO_SECRET_KEY`：生产环境必须替换为长随机值。
- `DJANGO_ALLOWED_HOSTS`：实际域名或公网访问地址，以逗号分隔。
- `DJANGO_CSRF_TRUSTED_ORIGINS`：HTTPS 域名，例如 `https://example.com`。
- `DJANGO_SECURE_HSTS_SECONDS`：仅当域名与 HTTPS 长期稳定后再开启，例如 `31536000`。
- `DEEPSEEK_API_KEY`、`DEEPSEEK_MODEL`：报告生成与复盘模型。
- `GITHUB_TOKEN`：只读公开仓库和适度提高 API 限额。
- `YOUTUBE_API_KEY`、`QWEN_API_KEY`：尚未配置时自动降级或保留扩展位。
- `DEEPSEEK_INPUT_COST_PER_M`、`DEEPSEEK_OUTPUT_COST_PER_M`：按供应商当前价格填写，单位为每百万 tokens；不填时只统计 tokens，不伪造人民币成本。
- `RESEARCH_MAX_SOURCES`：单次任务最多打开的正文来源数，默认 8；建议不要在没有扩容的 2G 主机上盲目调高。
- `WHISPER_MODEL_PATH`：faster-whisper-base 本地目录，服务器默认 `/srv/ocaml/models/faster-whisper-base`。
- `VIDEO_VISION_MAX_FRAMES`：单次视频任务发送给多模态视觉模型的均匀抽样帧数，默认 6；该请求复用 `DEEPSEEK_API_KEY` 与 `DEEPSEEK_MODEL`。
- `EVIDENCE_VISUAL_MAX_FRAMES`、`EVIDENCE_VISUAL_MAX_BYTES`：每个视频证据最多持久化的缩略图数量和单张上限，默认 4 张、350KB；只复用已有抽帧结果，不在报告请求阶段抓取。
- `VIDEO_DOWNLOAD_MAX_ATTEMPTS`、`VIDEO_RETRY_BACKOFF_SECONDS`：视频平台瞬时故障重试次数与初始退避。
- `YTDLP_COOKIES_FILE`：可选 Netscape Cookie 文件，权限应为 600，不提交仓库；仅使用本人已授权账号。
- `YTDLP_PROXY`：可选合法代理地址；当前云服务器出口被 Bilibili 412 风控时，换网络/代理是最直接的恢复方式。
- `YTDLP_IMPERSONATE`：默认 `chrome`，启用 curl-cffi 浏览器 TLS 指纹；无法解决 IP 级 412，但可降低其他站点的指纹拦截。

## 视频模型安装（约 148MB，不进入代码 ZIP）

本地 Windows 下载并校验：

```powershell
uv run python deploy/fetch_whisper_model.py --output private/models/faster-whisper-base
```

上传到服务器：

```powershell
scp -r private\models\faster-whisper-base root@服务器IP:/srv/ocaml/models/
```

服务器确认权限与哈希：

```bash
chown -R ocaml:ocaml /srv/ocaml/models/faster-whisper-base
sha256sum /srv/ocaml/models/faster-whisper-base/model.bin
```

期望 SHA-256：`d01c3014881c9c6f3133c182f3d2887eb6ca1c789a7538c5c007196857a0a6a9`。

## 导入已核验参考档案

私有金标准档案不进入代码 ZIP。需要时上传到服务器后执行：

```bash
cd /srv/ocaml
sudo -u ocaml .venv/bin/python manage.py import_reference_dossier /path/to/BV14RULzhERj.json
```

导入后同 URL 的任务会复用已核验证据与参考报告，`model_used=verified_reference`、token 为 0；没有档案的新视频仍走视频提取、上传兜底或动态分析。

2 核 2G 主机建议创建 2GB Swap。安装脚本会在磁盘余量超过 6GB 且无 Swap 时自动创建；也可手动执行 `fallocate -l 2G /swapfile && chmod 600 /swapfile && mkswap /swapfile && swapon /swapfile`，并写入 `/etc/fstab`。

## Debian 单机部署

以下示例面向 2 核 2G、单机、SQLite 和单 Worker。

1. 创建无登录权限用户 `ocaml`，将仓库放在 `/srv/ocaml`。
2. 用 `uv sync --no-dev` 创建 `.venv`，确认 `sqlite3` 可用并配置至少 1 GB Swap。
3. 权限设为 `chmod 600 /etc/ocaml/ocaml.env`，属主为 `root:ocaml`。
4. 执行迁移、`collectstatic --noinput`、`createsuperuser`。
5. 安装 `deploy/ocaml-web.service`、`deploy/ocaml-worker.service`、备份 service/timer 和 `deploy/Caddyfile.example`。
6. `systemctl enable --now ocaml-web ocaml-worker ocaml-backup.timer caddy`。
7. 通过 `curl http://127.0.0.1:8000/healthz` 与公网静态资源检查服务。

无域名阶段仅建议本人使用。管理端和 `/ops/` 在 Caddy 公网入口被关闭；管理员通过 SSH 隧道访问 `127.0.0.1:8000/django-admin/`。开放邀请用户前必须补域名、HTTPS、备案与安全 Cookie 配置。

## 备份与恢复

每天运行 `backup_database --keep 14`。备份成功不算完成，至少每季度执行一次恢复演练：

1. 停止 web 与 worker；
2. 将当前数据库改名保留；
3. 复制一份 `backups/db-*.sqlite3` 到 `db.sqlite3`；
4. 启动服务并检查 `/healthz`、登录、报告与分享页；
5. 确认无误后再决定是否删除旧数据库。

## 运行边界

- 单 Worker 同时只处理一项研究，禁止绕过队列直接批量抓取。
- 完整视频不长期落盘；只保存必要摘录、定位和用户显式提交的私有文件。
- 模型输出只做提取与写作；判决门槛、证据覆盖和分享权限由程序控制。
- 失败和重试保留审计事件，不把未完成 JSON 写入报告。
