from collections import defaultdict

from langgraph.graph import END, START, StateGraph

from app.agents.minutes_graph.state import (
    MaterialSegmentContext,
    MeetingMeta,
    MinutesGraphState,
)
from app.providers.llm import LLMProvider
from app.schemas.minutes import (
    MinutesActionItem,
    MinutesOverview,
    MinutesSectionItem,
    attach_stable_ids,
)

# 纪要生成系统提示词（约束先总览速读、后分块详述的阅读层次与严谨性）
MINUTES_SYSTEM_PROMPT = """你是一名专业的企业会议纪要整理专家。请根据提供的会议元信息与原始资料（音视频逐字稿或 Markdown 笔记），输出严谨、结构清晰的中文会议纪要 JSON。

严格要求：
1. 必须严格遵循目标 JSON Schema，不得输出任何额外字段或 Markdown 围栏。
2. overview.summary：用 2~4 句话高度概括会议背景、主题与总体成果。
3. overview.key_decisions：提炼已拍板的决定或明确共识（简明扼要，若无明确决策可返回空数组）。
4. sections：按议题拆分会议内容，体现「先总览速读、后分块详述」的层次：
   - title：简明议题标题；
   - overview：1~2 句结论性速览，供上半部快速扫读；
   - detail：详细展开讨论脉络、方案权衡、关键依据与边界（可使用清晰的 Markdown 分段或列表）。
5. action_items：仅提取会议中明确提到的具体可执行待办事项；若未明确负责人或截止时间，对应字段填 null，严禁编造；若提供了会议开始时间且资料中提到“本周五/下周一”等相对日期，尽量换算为 YYYY-MM-DD，否则保留原时间表述。
6. 严禁虚构原始资料中未提及的事实、人名、数据或结论。"""


def _format_timestamp_ms(ms: int | None) -> str:
    """将毫秒时间戳格式化为 MM:SS 展示文本"""
    if ms is None or ms < 0:
        return "00:00"
    total_seconds = ms // 1000
    minutes, seconds = divmod(total_seconds, 60)
    return f"{minutes:02d}:{seconds:02d}"


def build_minutes_user_prompt(
    meeting_meta: MeetingMeta,
    segments: list[MaterialSegmentContext],
) -> str:
    """将会议元信息与按资料分组的原始片段拼接为大模型输入上下文"""
    lines: list[str] = [
        f"会议主题：{meeting_meta['title']}",
        f"开始时间：{meeting_meta['start_time'] or '未填写'}",
        f"结束时间：{meeting_meta['end_time'] or '未填写'}",
        f"主持人：{meeting_meta['host'] or '未填写'}",
        f"参会人：{meeting_meta['participants'] or '未填写'}",
        f"会议议程：{meeting_meta['agenda'] or '未填写'}",
        "",
        "=== 会议原始资料 ===",
    ]

    grouped: dict[tuple[int, str, str], list[MaterialSegmentContext]] = defaultdict(list)
    for seg in segments:
        grouped[(seg["material_id"], seg["filename"], seg["source_type"])].append(seg)

    for (_, filename, source_type), items in grouped.items():
        sorted_items = sorted(items, key=lambda x: x["seq"])
        label = "音视频逐字稿" if source_type == "transcript" else "Markdown 资料"
        lines.append(f"\n### [{label}] {filename}")
        for seg in sorted_items:
            if source_type == "transcript":
                ts = _format_timestamp_ms(seg["start_ms"])
                speaker = seg["speaker"] or "未知说话人"
                lines.append(f"[{ts}] {speaker}: {seg['text']}")
            else:
                if seg["heading"]:
                    lines.append(f"## {seg['heading']}")
                lines.append(seg["text"])

    return "\n".join(lines).strip()


def build_minutes_graph(llm_provider: LLMProvider):
    """构建 MVP 单节点纪要生成 LangGraph（START -> generate -> END）"""

    async def generate_node(state: MinutesGraphState) -> MinutesGraphState:
        """汇总上下文调用 LLM 输出结构化纪要并补齐稳定条目 ID"""
        meeting_meta = state["meeting_meta"]
        segments = state["segments"]
        user_prompt = build_minutes_user_prompt(meeting_meta, segments)
        generated = await llm_provider.generate_structured_minutes(
            system_prompt=MINUTES_SYSTEM_PROMPT,
            user_prompt=user_prompt,
        )
        overview, sections, action_items = attach_stable_ids(generated)
        return {
            "user_prompt": user_prompt,
            "generated_minutes": generated,
            "overview": overview,
            "sections": sections,
            "action_items": action_items,
        }

    builder = StateGraph(MinutesGraphState)
    builder.add_node("generate", generate_node)
    builder.add_edge(START, "generate")
    builder.add_edge("generate", END)
    return builder.compile()


async def invoke_minutes_graph(
    llm_provider: LLMProvider,
    meeting_meta: MeetingMeta,
    segments: list[MaterialSegmentContext],
) -> tuple[MinutesOverview, list[MinutesSectionItem], list[MinutesActionItem]]:
    """执行纪要生成图并返回带稳定标识的 overview、sections 与 action_items"""
    graph = build_minutes_graph(llm_provider)
    result = await graph.ainvoke(
        {
            "meeting_meta": meeting_meta,
            "segments": segments,
        }
    )
    return result["overview"], result["sections"], result["action_items"]
