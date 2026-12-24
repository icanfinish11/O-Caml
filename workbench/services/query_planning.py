from __future__ import annotations

from workbench.models import Project, ResearchRun

from .ai import accumulate_ai_usage, chat_json


SYSTEM_PROMPT = """你是检索查询规划器，不是研究员。
你的唯一任务是把中文想法改写成适合公开搜索的短查询。
不得回答问题，不得断言事实，不得编造案例、价格、销量、URL 或结论。
只输出合法 JSON 对象，不输出 Markdown。"""


def plan_ai_search_queries(
    *,
    input_text: str,
    category: str,
    depth: str,
    seed_titles: list[str],
    run: ResearchRun,
    content_profile: dict | None = None,
) -> list[str]:
    limit = {"fast": 2, "standard": 3, "deep": 4}.get(depth, 3)
    category_label = Project.Category(category).label if category in Project.Category.values else category
    user_prompt = f"""原始想法：
{input_text[:1800]}

项目类别：{category_label}
已直接读取的标题（可能没有）：{'; '.join(seed_titles[:3]) or '无'}
已判定的内容品类（仅用于聚焦检索，不代表事实）：
{(content_profile or {}).get('profile', {}).get('label') or '待判定'}
候选生产流程：{'；'.join(step.get('stage', '') for step in (content_profile or {}).get('production_route', [])[:6]) or '无'}

请生成最多 {limit} 条短查询，覆盖：
- 1 条英文核心主题查询（便于国际资料与 GitHub 检索）；
- 1 条围绕已判定品类、工作流或工具角色的核实查询；
- 1 条失败、限制、问题或反方经验查询；
- 深度任务可再补 1 条开源实现、成本或替代方案查询。

每条查询控制在 12 个实词以内，不使用第一人称，不添加未经用户提供的产品版本或事实。
返回结构：{{"queries":["query 1","query 2"]}}"""
    result = chat_json(
        system_prompt=SYSTEM_PROMPT,
        user_prompt=user_prompt,
        operation="search_plan",
        run=run,
        max_tokens=600,
        temperature=0.1,
    )
    raw = result.data.get("queries")
    queries = []
    seen = set()
    if isinstance(raw, list):
        for item in raw:
            value = str(item or "").strip().strip('"')[:180]
            key = value.lower()
            if len(value) < 4 or key in seen:
                continue
            seen.add(key)
            queries.append(value)
            if len(queries) >= limit:
                break
    accumulate_ai_usage(run, result)
    return queries
