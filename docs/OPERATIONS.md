# O-Caml 开发与部署手册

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
