# 视频辅助插件评估

## dsh-see-now

- 来源：<https://github.com/SAOS-3624/dsh-see-now>
- 版本快照：v0.2.3，Apache-2.0。
- 结论：**不安装 Node/DSH 插件，移植最小算法思路。**
- 采用部分：低分辨率 HSV 变化分、亮度归一、变化峰值与均匀覆盖组合。
- 不采用部分：DSH 工具、屏幕/Camera 采集、悬浮窗、拼帧图片。RapidOCR 直接识别低清原帧更可靠。
- 实现：`workbench/video_worker.py` 中独立 Python 实现；许可证与 NOTICE 保存在 `third_party/dsh-see-now/`。

## dsh-realvoice

- 来源：<https://github.com/fourzkw/dsh-realvoice>
- 许可证：MIT。
- 结论：**不集成。**
- 原因：完整功能依赖 DSH Host/GUI、语音工作台、TTS 与音频理解模型；默认 SenseVoice 启动按预留内存 + 1024MiB 估算，在 1.75GiB 物理内存服务器上风险过高。
- 借鉴部分：重任务内存准入、单任务串行、失败可重试的产品策略。
- ASR 继续使用已实测可行的 faster-whisper-base int8：目标 134 秒日语音频本地约 4 秒完成，模型 145MB。

## 当前视频处理组合

1. yt-dlp 读取公开字幕或音轨，瞬时故障最多 3 次退避重试。
2. faster-whisper-base int8 在独立子进程转写，结束后释放模型。
3. 下载低清视频，以变化分 + 均匀兜底选择至多 16 帧；RapidOCR 提取画面文字，并从中均匀取至多 6 张缩略帧交给 DeepSeek 多模态模型判断媒介、体裁和制作线索。
4. 文字与画面均未取得足够正文时立即阻断，不搜索、不调用报告模型，只提供上传视频/音频/文字稿入口。

## 线上实测与风控边界

- 本机网络：Bilibili 目标视频可下载公开音频，134.5 秒音频转写 14 段、142 字，完整链路通过。
- 生产服务器：Bilibili 对当前云服务器 IP 返回 HTTP 412；`view`、legacy `playurl` 与 `yt-dlp --impersonate chrome` 均无法绕过。
- 因而系统在最多 3 次退避重试后进入 `needs_input`，展示失败原因并提供上传入口；不把平台风控伪装成内容分析成功。
- 如未来提供已授权 Cookie、合法代理或可访问网络，可通过环境变量恢复平台下载，无需改代码。
