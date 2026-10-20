"""
pipeline/orchestrator.py

把术语层 → 生成层（prompt组装 → 调模型 → 解析结果）串成一条完整流程，
对外暴露统一接口，供 API 路由（api/routes_generate.py，尚未实现）调用。
对照文档：小通 · 后端文件总览清单.docx → 模块5 · orchestrator.py（复杂度：中）

职责边界：
- 本模块是"胶水层"，不重新实现任何一层的业务逻辑——它只负责按正确的顺序
  调用 terminology/ 和 generation/ 下已有的函数，并处理它们之间的数据传递
  与失败重试策略
- 本模块不理解术语库的数据来源（是数据库查询还是内存字典），调用方通过
  OrchestratorInput 把双库数据整理好传进来——db 查询逻辑属于更上层
  （api/routes_generate.py 或专门的 repository 层，尚未实现）的职责
- 校验层（community/risk）不在本模块的第一版范围内——后端清单第五节
  明确把"先跑通单一命中场景，不含术语冲突插槽"到"补上术语冲突插槽解析、
  校验层"分成了两个阶段，本模块目前只做到"术语层 → 生成层"这一段，
  post_generation_check 留待专门接入 postcheck/community_check.py 和
  postcheck/risk_check.py 时再把这个模块扩展进来，不在这里预先搭一个
  占位骨架掺进来，避免写一堆当前用不上、行为未定的代码
"""

import re
import logging
from dataclasses import dataclass, field
from typing import Optional

from terminology.glossary_query import query_glossaries, GlossaryEntry, MatchOutcome
from terminology.csi_fallback import get_fallback_instruction
from generation.prompt_builder import (
    build_prompt,
    PromptBuildInput,
    TermSlot,
    WeightBands,
    StyleGuide,
)
from generation.qwen_client import call_qwen, QwenCallError
from generation.output_parser import parse_model_output, SlotParseError, ParsedSlot

logger = logging.getLogger("xiaotong.orchestrator")

# 插槽解析失败时的最大重试次数——对照 qwen_client.py 里"网络层面重试"与
# "内容格式重试"是两回事的说明，这里是后者：整段换个措辞更强调格式要求
# 后重新请求模型，不是简单地原样重发（原样重发大概率还是同样的错误）。
MAX_SLOT_PARSE_RETRIES = 2


class OrchestratorError(Exception):
    """
    统一对外的失败异常，包装底层各模块（qwen_client / output_parser）
    可能抛出的异常，让调用方（API 路由层）只需要认识这一种异常类型。
    """
    pass


@dataclass
class OrchestratorInput:
    """
    orchestrator.run_generate() 的输入。
    terms_to_check：需要跑术语层判定的词列表——本模块不负责"从原文里识别出
    哪些词是术语"这件事（那依赖 pgvector 语义检索或未来的候选表机制，
    retrieval.py 待设计），调用方必须已经准备好这份词表传进来。
    这是当前版本的一个明确简化，理由见文件顶部说明。
    """
    source_text: str
    terms_to_check: list[str]
    project_glossary: dict[str, GlossaryEntry]
    shared_glossary: dict[str, GlossaryEntry]
    weight_bands: Optional[WeightBands] = None
    style_guide: Optional[StyleGuide] = None
    temp_preference: Optional[str] = None
    lang: str = "zh"
    model: str = "qwen-max"


@dataclass
class GenerateResult:
    """
    对外的最终结果，字段形状直接对齐前端 messageStore[msgId] 需要的内容——
    调用方（API 路由层）拿到这个之后，只需要做字段名的映射（如果需要的话），
    不需要再做任何数据整形。
    """
    translated_plain: str          # 纯文本译文（插槽已用候选默认值展开，供 translated 字段）
    translated_html: str            # 带插槽占位标记的版本，供 translatedHtml 字段
    has_conflict: bool
    conflict_slots: list[ParsedSlot] = field(default_factory=list)
    raw_model_output: str = ""      # 保留原始输出供调试/日志排查，不建议直接展示给用户


def run_generate(input_data: OrchestratorInput) -> GenerateResult:
    """
    完整流程入口：术语层判定 → 组装prompt → 调模型 → 解析插槽 → 整理结果。

    抛出：OrchestratorError（术语层之后任何一步失败，包括模型调用失败、
          插槽解析重试耗尽仍然失败）
    """
    term_slots = _build_term_slots(input_data)

    prompt_input = PromptBuildInput(
        source_text=input_data.source_text,
        term_slots=term_slots,
        weight_bands=input_data.weight_bands,
        style_guide=input_data.style_guide,
        temp_preference=input_data.temp_preference,
        lang=input_data.lang,
    )
    system_prompt, user_prompt = build_prompt(prompt_input)

    parse_result, raw_output = _call_model_with_retry(
        system_prompt, user_prompt, model=input_data.model
    )

    return _build_generate_result(parse_result, raw_output)


def _build_term_slots(input_data: OrchestratorInput) -> list[TermSlot]:
    """
    对 terms_to_check 里的每个词跑一遍术语层判定（glossary_query.py），
    未命中的词额外补一条 csi_fallback.py 的 fallback 指令。

    这里的实现是逐词循环调用 query_glossaries()——当前版本的双库查询是
    内存字典查找，逐词调用没有性能问题；未来若 query_glossaries() 换成
    真正的数据库/pgvector 查询，这里可能需要改成批量查询接口以避免
    N 次数据库往返，但那是 glossary_query.py 内部实现变化的事，
    本函数的调用方式（传入词表、拿到结果列表）不需要跟着变。
    """
    term_slots: list[TermSlot] = []

    cultural_value = _band_to_representative_value(
        input_data.weight_bands.cultural if input_data.weight_bands else "mid"
    )

    for term in input_data.terms_to_check:
        query_result = query_glossaries(
            term, input_data.project_glossary, input_data.shared_glossary
        )

        fallback_instruction = None
        if query_result.outcome == MatchOutcome.NO_MATCH:
            fallback_instruction = get_fallback_instruction(
                term, cultural_value=cultural_value, lang=input_data.lang
            )

        term_slots.append(
            TermSlot(
                source_term=term,
                query_result=query_result,
                fallback_instruction=fallback_instruction,
            )
        )

    return term_slots


def _band_to_representative_value(band: str) -> int:
    """
    csi_fallback.get_fallback_instruction() 需要一个 0-100 的原始数值来换算档位，
    但 orchestrator 这一层拿到的 weight_bands 已经是三档标签（"low"/"mid"/"high"），
    不是原始滑块数值——因为 WeightBands 这个 dataclass（定义在 prompt_builder.py）
    本身就只存三档标签，不存原始值，这是 prompt_builder.py 那边的设计（滑块的
    具体数值只在前端展示、后端只关心落在哪个档位）。

    这里用每档的中间代表值反向换算回去，纯粹是为了复用 csi_fallback.py 现成的
    "数值→档位"换算函数，避免重新写一遍三档判断逻辑——用中间值可以确保换算
    结果必然落回同一档，不会因为边界值（如35/36分界）而出现意外跳档。
    """
    return {"low": 15, "mid": 50, "high": 85}.get(band, 50)


def _call_model_with_retry(
    system_prompt: str, user_prompt: str, model: str
) -> tuple:
    """
    调模型 + 解析插槽，解析失败时重试。

    重试策略说明：如果 output_parser.py 报告插槽格式有问题，这里选择的做法是
    "原样重新请求一次"（不修改 prompt），最多重试 MAX_SLOT_PARSE_RETRIES 次。
    这是当前版本的简化处理——更理想的做法应该是在重试时于 prompt 里追加一句
    "上次输出的插槽格式有误，请特别注意严格遵守格式要求"，但这需要
    prompt_builder.py 支持"追加纠错提示"这个能力，属于未来可以优化但
    不阻塞当前打通流程的点，这里先用最简单的方式让整条链路跑起来。
    """
    last_error: Optional[Exception] = None

    for attempt in range(1, MAX_SLOT_PARSE_RETRIES + 2):  # +2: 首次尝试 + 重试次数
        try:
            response = call_qwen(system_prompt, user_prompt, model=model)
        except QwenCallError as e:
            raise OrchestratorError(f"模型调用失败：{e}") from e

        try:
            parse_result = parse_model_output(response.text)
            return parse_result, response.text
        except SlotParseError as e:
            last_error = e
            logger.warning(
                "插槽解析失败（第 %d/%d 次尝试）：%s",
                attempt, MAX_SLOT_PARSE_RETRIES + 1, e,
            )

    raise OrchestratorError(
        f"插槽格式解析连续失败 {MAX_SLOT_PARSE_RETRIES + 1} 次，放弃重试。"
        f"最后一次错误：{last_error}"
    )


def _build_generate_result(parse_result, raw_output: str) -> GenerateResult:
    """
    把 output_parser.py 的 ParseResult 整理成对外的 GenerateResult。

    translated_plain 的生成方式：把 plain_html 里所有 HTML 标签剥掉——
    对于没有冲突插槽的情况这就是纯文本译文；对于有冲突插槽的情况，
    这个"纯文本"版本会显示插槽的占位文字（通常是第一个候选的文本），
    不是一句"确定"的译文——这与前端行为一致：衝突态消息在用户确定选择之前，
    translated 字段本来就只是一个占位展示，不代表最终译法（对照前端
    msgDemoConflict 的 translated 字段固定写死为保守策略候选文本的做法）。
    """
    has_conflict = len(parse_result.slots) > 0
    translated_plain = re.sub(r'<[^>]+>', '', parse_result.plain_html)

    return GenerateResult(
        translated_plain=translated_plain,
        translated_html=parse_result.plain_html,
        has_conflict=has_conflict,
        conflict_slots=parse_result.slots,
        raw_model_output=raw_output,
    )
