# O-Caml

O-Caml（工作名：现实校准台）是一个面向独立创作者的 PC Web 决策工具。它把“看到一个作品或宣传后想立即投入”的冲动，转成有证据、有反方、有停止条件的现实校准。

用户输入想法或链接后，系统围绕三个入口工作：

- **实证与案例**：寻找开源项目、上架产品、实践复盘和失败记录；
- **反驳审查**：核验被忽略的成本、致命假设和最强反证；
- **作品拆解**：分析真实技术栈、能力、预算、周期和可复现条件。

系统的核心约束是：证据不足时拒绝强行判决；每个明确判断都绑定可复核来源；实践结果必须回流复盘；模型不得展示或伪造私有思维链，只提供可审计的研究过程。

## 当前阶段

MVP 已实现并可本地运行：邀请注册、个人条件、文字/链接校准任务、可选作品类型补充说明、单 Worker 研究队列、无链接想法的自动扩检、GitHub/Bilibili/网页来源读取、视频字幕/ASR/关键帧 OCR 与抽样帧视觉理解、私有证据帧与来源链接图文对照、DeepSeek 证据报告、实践复盘、只读分享与运营台。搜索摘要仅作 T4 未核实线索；用户视频未读到正文会直接停止并要求上传，不生成推测报告。已核验参考档案可在平台风控时离线复用，核心报告先判断作品品类与制作流程，再包含能力矩阵、技术栈、学习顺序和错误路线。

- [产品需求文档](docs/PRD.md)
- [技术方案](docs/ARCHITECTURE.md)
- [开发与部署手册](docs/OPERATIONS.md)

快速运行：

```powershell
uv sync
Copy-Item .env.example .env
uv run python manage.py migrate
uv run python manage.py createsuperuser
uv run python manage.py runserver
```

另一个终端启动研究 Worker：

```powershell
uv run python manage.py run_research_worker --poll 2
```

## 技术基线

- Django 单体应用、服务端模板与少量原生 JavaScript；
- SQLite WAL、数据库任务表和单 Worker；
- systemd、Caddy、Gunicorn；
- DeepSeek 查询规划、DuckDuckGo/Bing RSS 发现、GitHub 仓库/Issue 搜索、官方文档、普通网页及大模型 API 的适配器层；
- 视频处理：yt-dlp、faster-whisper-base（CPU int8）、RapidOCR、DeepSeek 多模态抽样帧理解、固定兼容的 PyAV 18；瞬时故障最多 3 次退避重试，内容不可读时阻断并支持上传兜底；
- 默认私密，可创建有有效期、可撤销的只读分享链接。

真实用户案例、账号、成本和私有产物不进入公开仓库。

视频关键帧选择思路参考 Apache-2.0 的 `dsh-see-now`，详见 [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md)。
