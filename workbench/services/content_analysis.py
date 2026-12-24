from __future__ import annotations

import re
from collections import Counter

from workbench.models import ResearchRun


AI_TOOL_PATTERNS = {
    "可灵": r"可灵|kling",
    "Seedance": r"seedance|即梦",
    "Sora": r"\bsora\b",
    "Runway": r"runway",
    "Veo": r"\bveo\b",
    "Midjourney": r"midjourney",
    "Stable Diffusion": r"stable\s*diffusion|sdxl|illustrious",
    "ComfyUI": r"comfy\s*ui|comfyui",
    "Dify": r"\bdify\b",
    "ChatGPT": r"chatgpt|gpt[- ]?[45]|openai",
}
AI_SIGNAL_RE = re.compile(
    r"aigc|ai\s*生成|ai\s*视频|ai\s*动画|生成式视频|文生视频|图生视频|首尾帧|抽卡|数字人|可灵|kling|seedance|sora|runway|veo|comfyui|stable\s*diffusion|midjourney",
    re.I,
)
TWO_D_RE = re.compile(r"(?<![0-9a-z])2d(?![0-9a-z])|二维|日系|二次元|动漫|插画|赛璐璐|手绘|动画短片|动画mv|anime", re.I)
THREE_D_RE = re.compile(r"(?<![0-9a-z])3d(?![0-9a-z])|三维|三渲二|blender|c4d|maya|unreal|虚幻|建模", re.I)
LIVE_RE = re.compile(r"实拍|真人|口播|vlog|探店|访谈|录播", re.I)
MOTION_RE = re.compile(r"动态图形|信息图|数据可视化|ui\s*演示|mg动画|滑屏|课件|ppt", re.I)
CONFIRMED_RE = re.compile(r"作者.{0,12}(确认|回复|说过|表示)|创作者.{0,12}(确认|回复|说过)|已确认|一手证实", re.I)
GENERIC_ANIMATION_RE = re.compile(r"动画|anime|animation", re.I)
SCREEN_RE = re.compile(r"录屏|屏幕录制|软件演示|操作演示|screencast|screen\s*recording", re.I)
NEGATED_NOTE_RE = re.compile(
    r"(?:不是|并非|非|没有使用|没用|不含|排除)\s*(?:纯)?\s*(?:ai\s*生成|aigc|生成式视频|ai|3d|三维|三渲二|blender|c4d|maya|unreal|虚幻|2d|二维|日系|二次元|实拍|真人|录屏|动态图形)",
    re.I,
)


def _safe_dict(value) -> dict:
    return value if isinstance(value, dict) else {}


def _semantic_text(value: str) -> str:
    return re.sub(r"https?://\S+", " ", value or "")


def _extract_product_note_signal(note: str) -> dict:
    raw = re.sub(r"\s+", " ", str(note or "")).strip()
    if not raw:
        return {"used": False, "ignored": False, "mediums": [], "ai": False, "tools": [], "summary": ""}
    cleaned = NEGATED_NOTE_RE.sub(" ", _semantic_text(raw))
    mediums = []
    is_three_d = bool(THREE_D_RE.search(cleaned))
    if TWO_D_RE.search(cleaned) or (GENERIC_ANIMATION_RE.search(cleaned) and not is_three_d):
        mediums.append("2d_animation")
    if is_three_d:
        mediums.append("3d_animation")
    if LIVE_RE.search(cleaned):
        mediums.append("live_action")
    if SCREEN_RE.search(cleaned):
        mediums.append("screen_recording")
    elif MOTION_RE.search(cleaned):
        mediums.append("motion_graphics")
    tools = [name for name, pattern in AI_TOOL_PATTERNS.items() if re.search(pattern, cleaned, re.I)]
    ai_signal = bool(AI_SIGNAL_RE.search(cleaned)) or bool(tools)
    medium_labels = {
        "2d_animation": "2D/二维动画",
        "3d_animation": "3D/三维动画",
        "live_action": "实拍/真人视频",
        "screen_recording": "录屏/软件演示",
        "motion_graphics": "动态图形/界面演示",
    }
    parts = [medium_labels[key] for key in mediums]
    if ai_signal:
        parts.append("AI/AIGC 制作线索")
    if tools:
        parts.append("提到工具：" + "、".join(tools[:6]))
    summary = "；".join(parts)
    return {
        "used": bool(summary),
        "ignored": bool(raw and not summary),
        "mediums": list(dict.fromkeys(mediums)),
        "ai": ai_signal,
        "tools": tools,
        "summary": summary,
    }


def _collect_signals(run: ResearchRun) -> dict:
    evidence = list(run.evidence_items.exclude(source_type="search_snippet"))
    texts = [run.project.title, run.project.input_text]
    tags: list[str] = []
    confirmed_tools: list[str] = []
    visual_records: list[dict] = []
    author_confirmed = False
    has_external_metadata = False
    for item in evidence:
        excerpt = (item.excerpt or "")[:6000]
        if item.source_type == "video_content":
            excerpt = excerpt.split("【抽样帧画面理解", 1)[0]
        texts.extend([item.title or "", excerpt])
        metadata = _safe_dict(item.metadata)
        raw_tags = metadata.get("tags") or []
        if isinstance(raw_tags, str):
            raw_tags = [raw_tags]
        tags.extend(str(tag).strip() for tag in raw_tags if str(tag).strip())
        raw_tools = metadata.get("confirmed_tools") or []
        if isinstance(raw_tools, list):
            confirmed_tools.extend(str(tool).strip() for tool in raw_tools if str(tool).strip())
        visual = _safe_dict(metadata.get("visual_analysis"))
        if visual.get("status") == "completed":
            visual_records.append(visual)
        if item.source_type not in {"video_content", "uploaded_transcript"} and item.is_direct:
            has_external_metadata = True
        if item.source_type in {"author_comments", "reference_dossier"} or metadata.get("reference"):
            author_confirmed = True
    text = "\n".join(part for part in texts if part)
    product_note = getattr(run.project, "product_note", "") or ""
    user_note_signal = _extract_product_note_signal(product_note)
    if CONFIRMED_RE.search(text):
        author_confirmed = True
    return {
        "evidence": evidence,
        "text": text,
        "tags": list(dict.fromkeys(tags)),
        "confirmed_tools": list(dict.fromkeys(confirmed_tools)),
        "visuals": visual_records,
        "author_confirmed": author_confirmed,
        "has_external_metadata": has_external_metadata,
        "product_note": product_note,
        "user_note_signal": user_note_signal,
    }


def _visual_medium(visuals: list[dict]) -> tuple[str, dict]:
    mediums = [str(item.get("medium") or "unknown") for item in visuals]
    counts = Counter(medium for medium in mediums if medium != "unknown")
    if not counts:
        return "unknown", {}
    medium, _ = counts.most_common(1)[0]
    chosen = next((item for item in visuals if item.get("medium") == medium), visuals[0])
    if medium == "mixed":
        visual_text = "\n".join(
            part
            for part in [
                str(chosen.get("summary") or ""),
                str(chosen.get("visual_style") or ""),
                " ".join(str(item) for item in (chosen.get("visible_content") or [])),
            ]
            if part
        )
        if TWO_D_RE.search(visual_text) or "2D" in visual_text:
            return "2d_animation", chosen
    return medium, chosen


def _ai_evidence(signals: dict, chosen_visual: dict) -> tuple[str, str, list[str]]:
    visual_ai = _safe_dict(chosen_visual.get("ai_generation"))
    visual_status = str(visual_ai.get("status") or "uncertain")
    visual_confidence = str(visual_ai.get("confidence") or "low")
    semantic_text = _semantic_text(signals["text"] + "\n" + "\n".join(signals["tags"]))
    text_ai = bool(AI_SIGNAL_RE.search(semantic_text))
    note_ai = bool(signals["user_note_signal"].get("ai"))
    reasons = []
    if signals["confirmed_tools"]:
        reasons.append("作者或参考档案明确提到：" + "、".join(signals["confirmed_tools"][:6]))
    elif text_ai:
        matched = sorted(
            {name for name, pattern in AI_TOOL_PATTERNS.items() if re.search(pattern, semantic_text, re.I)}
        )
        reasons.append("标题、简介、标签或正文出现 AI 制作信号" + ("：" + "、".join(matched[:6]) if matched else ""))
    if note_ai:
        reasons.append("用户补充说明提到 AI/AIGC 制作线索（仅用户陈述，未独立核实）")
    if visual_ai.get("signals"):
        reasons.extend(str(item)[:180] for item in visual_ai.get("signals", [])[:4])

    if signals["confirmed_tools"] or (signals["author_confirmed"] and (text_ai or visual_status in {"confirmed", "likely"})):
        status = "confirmed"
        confidence = "high"
    elif visual_status == "confirmed":
        status = "confirmed"
        confidence = "medium"
    elif visual_status == "likely" or text_ai:
        status = "likely"
        confidence = "medium" if visual_status == "likely" else visual_confidence
    elif visual_status == "unlikely":
        status = "uncertain" if note_ai else "unlikely"
        confidence = "low" if note_ai else "medium"
    elif note_ai:
        status = "likely"
        confidence = "medium" if chosen_visual else "low"
    else:
        status = "uncertain"
        confidence = "low"
    if not reasons:
        reasons.append("没有取得作者制作说明；AI 生成状态只能保持待确认")
    return status, confidence, reasons


def _classify(signals: dict, medium: str, chosen_visual: dict, ai_status: str, ai_confidence: str) -> tuple[str, str, str, str]:
    corpus = _semantic_text(signals["text"] + "\n" + "\n".join(signals["tags"]))
    note_mediums = signals["user_note_signal"].get("mediums") or []
    user_medium = note_mediums[0] if len(note_mediums) == 1 else None
    effective_medium = medium if medium != "unknown" else (user_medium or "unknown")
    user_only_medium = medium == "unknown" and user_medium is not None
    explicit_medium = effective_medium != "unknown"
    is_two_d = effective_medium == "2d_animation" or (not explicit_medium and bool(TWO_D_RE.search(corpus)))
    is_three_d = effective_medium == "3d_animation" or (not explicit_medium and bool(THREE_D_RE.search(corpus)))
    is_live = effective_medium == "live_action" or (not explicit_medium and bool(LIVE_RE.search(corpus)))
    is_motion = effective_medium in {"motion_graphics", "screen_recording", "text_or_slides"} or (
        not explicit_medium and bool(MOTION_RE.search(corpus))
    )
    genre = str(chosen_visual.get("genre") or "").strip()

    if is_two_d and ai_status in {"confirmed", "likely"}:
        label = "2D AIGC 动画（用户补充；来源待核验）" if user_only_medium else ("2D AIGC 动画/叙事视频" if genre else "2D AIGC 动画视频")
        if ai_status == "confirmed" and ai_confidence == "high":
            confidence = "high"
        elif medium != "unknown" or ai_confidence == "medium":
            confidence = "medium"
        else:
            confidence = "low"
        return "2d_aigc", label, confidence, genre or "动画短片/MV/剧情片段"
    if is_two_d:
        confidence = "medium" if medium == "2d_animation" else "low"
        return "2d_animation", "2D AIGC 动画（同类型复现；原片来源待核验）", confidence, genre or "2D 动画"
    if is_three_d:
        label = "3D AIGC 动画视频" if ai_status in {"confirmed", "likely"} else "3D 动画/建模视频"
        confidence = "medium" if medium != "unknown" else "low"
        return "3d_aigc" if ai_status in {"confirmed", "likely"} else "3d_animation", label, confidence, genre or "3D 动画"
    if is_live:
        label = "AI 辅助实拍/数字人视频" if ai_status in {"confirmed", "likely"} else "实拍/口播视频"
        return "live_action", label, "medium" if medium == "live_action" else "low", genre or "实拍内容"
    if is_motion:
        label = "动态图形/AI 视觉包装" if ai_status in {"confirmed", "likely"} else "动态图形/界面演示"
        return "motion_graphics", label, "medium" if medium != "unknown" else "low", genre or "动态图形"
    return "general_video", "数字视频/待进一步判定", "low", genre or "待判定"


def _toolchain_for(profile_key: str, confirmed_tools: list[str]) -> list[dict]:
    if profile_key not in {"2d_aigc", "2d_animation"}:
        return []
    video_tools = confirmed_tools or ["Seedance", "可灵"]
    return [
        {
            "role": "导演、分镜与提示词",
            "tools": ["GPT / Claude / DeepSeek", "分镜表（表格、Notion 或 JSON）", "参考板与风格圣经"],
            "certainty": "推荐基础",
            "note": "先把镜头、时长、台词、首尾帧和禁止项写清，再批量生成。",
        },
        {
            "role": "关键帧与角色一致性",
            "tools": ["ComfyUI", "Stable Diffusion / SDXL / Illustrious 或 FLUX", "ControlNet / IP-Adapter / LoRA"],
            "certainty": "候选工具链",
            "note": "ComfyUI 负责可复用生图画布；具体底座按 2D 画风实测选择。",
        },
        {
            "role": "批量编排与资产台账",
            "tools": ["Dify / Coze（可选）", "ComfyUI API", "Python + 表格/SQLite"],
            "certainty": "可选增效",
            "note": "Dify 负责编排模型与任务，不替代 ComfyUI/Stable Diffusion 的图像画布。",
        },
        {
            "role": "图生视频与抽卡",
            "tools": video_tools + ["多候选对比与首尾帧控制"],
            "certainty": "已确认工具" if confirmed_tools else "候选工具链",
            "note": "用同一分镜固定画幅、动作和镜头，比较 3–5 个候选后再采用。",
        },
        {
            "role": "剪辑、字幕与动效",
            "tools": ["DaVinci Resolve / 剪映 / Premiere", "After Effects / Fusion"],
            "certainty": "推荐基础",
            "note": "字幕、数字和界面元素应在后期保持可控，不依赖视频模型直接生成。",
        },
        {
            "role": "配音、音乐与混音",
            "tools": ["TTS 或真人配音", "Suno / Stable Audio", "Audition / Fairlight"],
            "certainty": "推荐基础",
            "note": "先锁画面时长，再对齐配音、音乐、音效和字幕。",
        },
    ]


def _route_2d_animation(profile_key: str, confirmed_tools: list[str]) -> list[dict]:
    video_stack = " / ".join(confirmed_tools) if confirmed_tools else "Seedance / 可灵（同代版本横向测试）"
    basis = "已确认" if confirmed_tools else "候选路线"
    return [
        {
            "stage": "导演、剧本与分镜设计",
            "goal": "把主题压缩成能在 30–45 秒内成立的镜头叙事，先定节奏再定工具。",
            "workflow": "写一句故事核心与角色关系；制作 8–12 行分镜表，每行含时长、构图、动作、台词、转场和首尾画面；确定 2–3 个反复出现的视觉母题。",
            "stack": "GPT / Claude / DeepSeek 辅助编剧；分镜表和参考板；摄影构图与剪辑节奏基础",
            "output": "故事梗概 + 角色/画风圣经 + 逐镜分镜表",
            "acceptance": "不看成片也能从分镜表复原节奏，且每个镜头有明确起止画面。",
            "basis": "推荐基础",
        },
        {
            "stage": "角色设定与关键帧生图",
            "goal": "先生成可控、可复用的角色和场景静帧，避免直接抽视频导致角色漂移。",
            "workflow": "固定角色三视图、服装、配色和画风；用参考图/ControlNet/IP-Adapter/LoRA 锁定特征；按分镜批量生成首帧和尾帧，保留 seed、模型、提示词与筛选结果。",
            "stack": "ComfyUI + Stable Diffusion/SDXL/Illustrious 或 FLUX；ControlNet、IP-Adapter、LoRA；GPT/Claude 写提示词；Dify/Coze 可做任务编排",
            "output": "角色圣经、场景板、每镜首尾帧候选",
            "acceptance": "同一角色跨镜头在脸型、发型、服装和配色上保持一致；文字和界面元素不交给图像模型乱写。",
            "basis": "候选路线",
        },
        {
            "stage": "搭建生成工作流与画布骨架",
            "goal": "把一次性提示词变成可重跑、可追溯的镜头生产系统。",
            "workflow": "先搭通一个角色的单镜头工作流，再扩成可替换提示词/参考图/seed 的模板；建立镜头清单，记录版本、成本、失败原因和采用状态；确认有效后才批量化。",
            "stack": "ComfyUI 工作流 JSON；Dify / Coze 或 Python 编排；表格/SQLite 台账；本地/对象存储备份",
            "output": "一套可复用工作流 + 镜头资产台账 + 单镜头验收记录",
            "acceptance": "换一句台词或一个镜头仍能复用流程，且任何成片镜头都能回溯到源图和生成参数。",
            "basis": "推荐基础",
        },
        {
            "stage": "图生视频与抽卡筛选",
            "goal": "把首尾帧变成可用动作片段，并控制抽卡成本和候选质量。",
            "workflow": "按镜头分别生成 3–5 个 3–8 秒候选；优先检查脸、手、口型、动作连续性、背景透视和镜头运动；失败就退回首尾帧或缩短动作，不把整片压进一次生成。",
            "stack": video_stack + "；首尾帧/参考图控制；候选筛选表与成本记录",
            "output": "逐镜可用视频片段与未采用候选记录",
            "acceptance": "相邻镜头人物、服装、光线和场景方向可接；明显崩坏镜头可定位到重生成或后期修补。",
            "basis": basis,
        },
        {
            "stage": "剪辑、字幕与动效包装",
            "goal": "把短视频片段剪成完整节奏，并让文字、字幕和图形保持可控。",
            "workflow": "先做粗剪锁时长，再做匹配剪辑、遮挡修补、调色与声音节奏；字幕、计数、图标和 UI 用后期图层完成；按手机与桌面各检查一遍。",
            "stack": "DaVinci Resolve / 剪映 / Premiere；After Effects / Fusion；FFmpeg/Remotion（可选）",
            "output": "锁定画面的粗剪与包装版",
            "acceptance": "没有穿帮跳切、字幕遮挡或声画错位；整片节奏不依赖单个漂亮镜头。",
            "basis": "推荐基础",
        },
        {
            "stage": "声音、交付与复盘",
            "goal": "完成声音闭环和可发布交付，并用真实结果决定是否扩大投入。",
            "workflow": "锁定画面后生成或录制配音、音乐与音效；逐句对齐字幕；检查授权和 AI 标识；试发 15–45 秒样片，记录每镜抽卡次数、成本和采用率。",
            "stack": "TTS / 真人配音；Suno / Stable Audio；Audition / Fairlight；剪映/Resolve 字幕",
            "output": "可发布样片 + 成本/失败复盘表",
            "acceptance": "人声清晰、音乐不盖对白、字幕准确；样片达到预设验收线后才扩展整片。",
            "basis": "推荐基础",
        },
    ]


def _fallback_route(profile_key: str) -> list[dict]:
    if profile_key == "2d_animation":
        return [
            {
                "stage": "确认制作媒介",
                "goal": "先分清是 AI 生图生视频、传统二维逐帧、绑定动画还是实拍加动画包装。",
                "workflow": "对照 3–5 个关键帧检查角色线条、背景透视、动作连续性和制作说明；找到作者一手说明后再选主路线。",
                "stack": "分镜表、关键帧对照、作者评论/简介/制作花絮",
                "output": "制作媒介判断与待核实清单",
                "acceptance": "至少有一条作者或画面证据能区分 AI 视频与传统二维动画。",
                "basis": "待确认",
            }
        ]
    return [
        {
            "stage": "补齐作品正文与制作证据",
            "goal": "先确认作品究竟是什么，再推导工具链。",
            "workflow": "读取视频画面、转写、标题、标签和作者说明；缺少关键资料时先补充，不用无关搜索结果替代。",
            "stack": "视觉抽帧、语音转写、OCR、来源元数据",
            "output": "作品品类与证据清单",
            "acceptance": "结论能区分已确认、疑似和未知，并说明使用的资料。",
            "basis": "推荐基础",
        }
    ]


def build_content_profile(run: ResearchRun) -> dict:
    signals = _collect_signals(run)
    note_signal = signals["user_note_signal"]
    medium, chosen_visual = _visual_medium(signals["visuals"])
    ai_status, ai_confidence, ai_reasons = _ai_evidence(signals, chosen_visual)
    profile_key, label, confidence, genre = _classify(signals, medium, chosen_visual, ai_status, ai_confidence)
    basis = []
    if chosen_visual:
        visual_ai = _safe_dict(chosen_visual.get("ai_generation"))
        basis.append(
            {
                "source": "抽样帧画面理解",
                "finding": "；".join(
                    part
                    for part in [
                        str(chosen_visual.get("summary") or "").rstrip("。"),
                        f"媒介={medium}",
                        f"AI生成={visual_ai.get('status') or 'uncertain'}",
                    ]
                    if part
                ),
                "weight": "strong",
            }
        )
    if note_signal.get("used"):
        basis.append(
            {
                "source": "用户补充说明（仅线索）",
                "finding": f"用户描述包含：{note_signal.get('summary')}；未作为已核实事实，只用于补足品类判断。",
                "weight": "limited",
            }
        )
    if signals["tags"] or signals["has_external_metadata"]:
        basis.append(
            {
                "source": "标题、标签与简介",
                "finding": "；".join(signals["tags"][:10]) or "已读取平台元数据，但没有决定性 AI 信号",
                "weight": "supporting",
            }
        )
    if signals["confirmed_tools"]:
        basis.append(
            {
                "source": "作者说明/参考档案",
                "finding": "确认工具：" + "、".join(signals["confirmed_tools"][:8]),
                "weight": "strong",
            }
        )
    elif AI_SIGNAL_RE.search(_semantic_text(signals["text"])):
        basis.append(
            {
                "source": "正文/转写中的制作信号",
                "finding": "；".join(ai_reasons[:4]),
                "weight": "supporting",
            }
        )
    if not chosen_visual:
        basis.append(
            {
                "source": "画面抽帧",
                "finding": "未取得可分析的视频帧；不得仅凭音频或字幕断言画面媒介。",
                "weight": "limited",
            }
        )

    limitations = []
    if not chosen_visual:
        limitations.append("没有可用的画面抽样，视觉品类判断缺少直接证据。")
    if not signals["has_external_metadata"]:
        limitations.append("原链接标题、标签、作者留言未读取成功；品类主要依据上传内容和抽样帧。")
    note_mediums = note_signal.get("mediums") or []
    if chosen_visual and len(note_mediums) == 1 and medium != note_mediums[0]:
        limitations.append("用户补充说明与抽样帧的媒介判断不一致；以画面证据为主，用户说明保留待核验。")
    elif note_signal.get("used") and not chosen_visual:
        limitations.append("品类判断使用了用户补充线索；它属于用户陈述，尚未被独立证据确认。")
    elif note_signal.get("ignored"):
        limitations.append("用户补充说明没有可识别的品类、媒介或制作线索，已从品类判断中忽略。")
    if not signals["confirmed_tools"]:
        limitations.append("没有作者确认的具体工具；下列工具链是同行路线候选，不是对原作者用法的断言。")
    if ai_status != "confirmed":
        limitations.append("AI 生成状态尚未由作者或元数据确认；画面相似性只能作疑似判断。")
        if profile_key == "2d_animation":
            limitations.append("下列 2D AIGC 流程是为复现同风格作品给出的候选路线，不代表原片作者已采用该流程。")

    ai_label = {"confirmed": "已确认", "likely": "疑似", "uncertain": "待确认", "unlikely": "暂不认为"}.get(
        ai_status, "待确认"
    )
    confidence_label = {"high": "高", "medium": "中", "low": "低"}.get(confidence, "低")
    basis_prefix = "根据用户补充线索与已读取内容" if note_signal.get("used") else "根据已读取内容"
    profile = {
        "key": profile_key,
        "label": label,
        "genre": genre,
        "confidence": confidence,
        "confidence_label": confidence_label,
        "ai_generation_status": ai_status,
        "ai_generation_label": ai_label,
        "route_family": "2d_aigc" if profile_key in {"2d_aigc", "2d_animation"} else profile_key,
        "user_note_status": "used" if note_signal.get("used") else ("ignored" if note_signal.get("ignored") else "none"),
        "user_note_summary": note_signal.get("summary") or "",
        "summary": (
            f"{basis_prefix}，初步判定为「{label}」（{confidence_label}置信，AI 生成状态：{ai_label}）。"
            + (f" 画面摘要：{str(chosen_visual.get('summary') or '')[:180]}" if chosen_visual else "")
        ),
        "evidence_basis": basis,
        "limitations": limitations,
    }
    if profile_key in {"2d_aigc", "2d_animation"}:
        route = _route_2d_animation(profile_key, signals["confirmed_tools"])
    else:
        route = _fallback_route(profile_key)
    return {
        "profile": profile,
        "production_route": route,
        "toolchain": _toolchain_for(profile_key, signals["confirmed_tools"]),
    }


def apply_content_profile(report_data: dict, bundle: dict) -> dict:
    deep = report_data.get("deep_analysis")
    if not isinstance(deep, dict):
        deep = {}
        report_data["deep_analysis"] = deep
    deep["content_profile"] = bundle.get("profile") or {}
    deep["production_route"] = bundle.get("production_route") or []
    deep["toolchain"] = bundle.get("toolchain") or []
    return report_data
