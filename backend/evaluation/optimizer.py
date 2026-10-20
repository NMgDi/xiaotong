"""
evaluation/optimizer.py

按用户调整后的五维权重，对"原文 + 当前译文"重新生成一版优化译文。
对接前端 viewOptimize 的 showOptimizeResult() —— 替换掉此前写死在
前端的 msg2 演示 variants，让优化结果由真实生成引擎产出。

与 pipeline/orchestrator.py（首次生成）的关系：
- 首次生成是"从原文直接翻译"，本模块是"在已有译文基础上定向改写"——
  输入多了 current_translation，prompt 的核心指令从"翻译"变为
  "保留原译文与原文语义对齐的部分，只按权重指令调整指定维度"
- 五个维度的三档指令在此组装（首次生成只消费 cultural/readability 两个
  维度，优化面板允许用户调整全部五维，所以这里需要五维的完整映射表）。
  cultural / readability 直接复用现成模块的定案文本（csi_fallback /
  prompt_builder 的指令表），community / official / risk 三个维度在
  weight-mapping.json 里驱动的是校验层而非生成层，没有现成的生成端
  指令文本，这里按各维度语义补写三档指令，措辞原则与现有指令表一致
  （一句可执行的翻译指令，不解释理论）

输出：{"optimized": "优化后的译文", "change_note": "本次改了什么的一句话说明"}
"""

import json
import logging
import re
from dataclasses import dataclass
from typing import Optional

from generation.qwen_client import call_qwen, QwenCallError
from terminology.csi_fallback import get_fallback_instruction, CulturalBand

logger = logging.getLogger("xiaotong.optimizer")

MAX_OPTIMIZE_PARSE_RETRIES = 2

VALID_BANDS = {"low", "mid", "high"}


@dataclass
class DimensionWeight:
    """单个维度的调整值：value 是滑块原始数值（0-100），band 是三档标签"""
    value: int
    band: str  # "low" | "mid" | "high"


# ---- community / official / risk 三维的生成端指令表 ----
# （cultural 走 csi_fallback，readability 走 prompt_builder._SYNTAX_INSTRUCTIONS，
#   二者不在这里重复定义，避免两处维护同一份文本）
_DIM_INSTRUCTIONS: dict[str, dict[str, dict[str, str]]] = {
    "community": {
        "low": {
            "zh": "不必迎合社群既有惯用译法，优先忠实原文自身的表达",
            "en": "Do not chase community conventions; prioritize fidelity to the source's own expression.",
        },
        "mid": {
            "zh": "在忠实原文的前提下，可参考目标社群已习惯的表达方式，自然融入即可",
            "en": "While staying faithful, naturally align with expressions the target community is used to.",
        },
        "high": {
            "zh": "优先采用目标受众社群里已经流行、有认知基础的惯用译法，即使它对原文有所偏离",
            "en": "Prefer renderings already popular and recognizable in the target community, even if they deviate from the source.",
        },
    },
    "official": {
        "low": {
            "zh": "不要求与任何既定官方译法一致，按本次上下文自由处理专名与术语",
            "en": "No requirement to match any established official rendering; handle proper nouns freely in context.",
        },
        "mid": {
            "zh": "若存在广为人知的通行译名，优先采用；其余术语按上下文处理",
            "en": "If a widely recognized official rendering exists, adopt it; handle the rest per context.",
        },
        "high": {
            "zh": "专名与术语必须严格采用既定官方译法（若提供），不得自行变体",
            "en": "Proper nouns and terms must strictly use the established official renderings (if provided), with no variants.",
        },
    },
    "risk": {
        "low": {
            "zh": "忠实保留原文的表述强度，不做额外软化或回避",
            "en": "Keep the source's expressive intensity faithfully; do not additionally soften or evade.",
        },
        "mid": {
            "zh": "正常翻译，仅在明显易引发争议的措辞处做适度软化",
            "en": "Translate normally; only moderately soften wording that is clearly contentious.",
        },
        "high": {
            "zh": "主动规避政治、宗教、歧视等敏感表述，用中性措辞替换高风险说法，同时尽量保住原意",
            "en": "Proactively avoid politically/religiously sensitive or discriminatory wording; replace high-risk phrasing neutrally while preserving meaning.",
        },
    },
}


class OptimizeError(Exception):
    """优化链路的统一失败异常"""


def run_optimize(
    source_text: str,
    current_translation: str,
    weights: dict[str, DimensionWeight],
    temp_preference: Optional[str] = None,
    lang: str = "zh",
) -> dict:
    """
    优化入口。weights 的 key 是五个维度名（缺维度按 mid 处理）。
    抛出 OptimizeError。返回 {"optimized": ..., "change_note": ...}。
    """
    system_prompt, user_prompt = _build_prompts(
        source_text, current_translation, weights, temp_preference, lang
    )

    last_error: Optional[Exception] = None
    for attempt in range(1, MAX_OPTIMIZE_PARSE_RETRIES + 2):
        try:
            response = call_qwen(
                system_prompt, user_prompt,
                model="qwen-max", temperature=0.3, timeout_seconds=120,
            )
        except QwenCallError as e:
            raise OptimizeError(f"模型调用失败：{e}") from e

        try:
            return _parse_optimize_json(response.text)
        except OptimizeError as e:
            last_error = e
            logger.warning("优化 JSON 解析失败（第 %d/%d 次尝试）：%s",
                           attempt, MAX_OPTIMIZE_PARSE_RETRIES + 1, e)

    raise OptimizeError(f"优化输出解析连续失败，最后一次错误：{last_error}")


def _cultural_instruction(band: str, lang: str) -> str:
    """复用 csi_fallback 的三档文化保真指令——用各档中间代表值换算，
    与 orchestrator._band_to_representative_value 同一套做法"""
    value = {"low": 15, "mid": 50, "high": 85}.get(band, 50)
    return get_fallback_instruction("__optimize__", cultural_value=value, lang=lang).instruction_text


def _readability_instruction(band: str, lang: str) -> str:
    """复用 prompt_builder 的句法层三档指令文本（同一份定案，不再另写）"""
    from generation.prompt_builder import _SYNTAX_INSTRUCTIONS
    return _SYNTAX_INSTRUCTIONS[band if band in VALID_BANDS else "mid"][lang]


def _build_prompts(
    source_text: str,
    current_translation: str,
    weights: dict[str, DimensionWeight],
    temp_preference: Optional[str],
    lang: str,
) -> tuple[str, str]:
    if lang == "en":
        system_prompt = (
            "You are a professional translation refiner on the Xiaotong platform. "
            "You will receive a source text and a current translation. Produce an "
            "improved version of the translation by following the per-dimension "
            "instructions given in the user message — keep everything that already "
            "aligns with the source and only shift the aspects the instructions target. "
            "You must output ONLY one JSON object of this exact shape, no other text:\n"
            '{"optimized": "the improved translation", "change_note": "one sentence stating what was adjusted and why"}'
        )
    else:
        system_prompt = (
            "你是小通平台上的专业译文打磨师。你会收到一段原文和一版当前译文。"
            "请在保持译文与原文语义对齐的前提下，严格按照用户消息里给出的分维度指令，"
            "只调整指令所指向的方面，其余部分尽量保留。"
            "你必须只输出一个 JSON 对象，形状如下，不要输出任何其他文字：\n"
            '{"optimized": "优化后的译文", "change_note": "一句话说明本次调整了什么、为什么"}'
        )

    sections: list[str] = []

    if temp_preference:
        header = "本次临时偏好（最高优先级）" if lang == "zh" else "Temporary preference (highest priority)"
        sections.append(f"【{header}】\n{temp_preference}")

    dim_titles = {
        "cultural": ("文化保真度", "Cultural fidelity"),
        "readability": ("可读性", "Readability"),
        "community": ("社群契合度", "Community fit"),
        "official": ("官方术语一致性", "Official consistency"),
        "risk": ("风险规避度", "Risk avoidance"),
    }
    lines = []
    for dim in ("cultural", "readability", "community", "official", "risk"):
        w = weights.get(dim) or DimensionWeight(value=50, band="mid")
        band = w.band if w.band in VALID_BANDS else "mid"
        if dim == "cultural":
            instr = _cultural_instruction(band, lang)
        elif dim == "readability":
            instr = _readability_instruction(band, lang)
        else:
            instr = _DIM_INSTRUCTIONS[dim][band][lang]
        title = dim_titles[dim][0] if lang == "zh" else dim_titles[dim][1]
        lines.append(f"- {title}（{band}）：{instr}")

    header = "调整指令（按维度逐条执行）" if lang == "zh" else "Adjustment instructions (per dimension)"
    sections.append(f"【{header}】\n" + "\n".join(lines))

    if lang == "en":
        sections.append(f"【Source text】\n{source_text}")
        sections.append(f"【Current translation to refine】\n{current_translation}")
    else:
        sections.append(f"【原文】\n{source_text}")
        sections.append(f"【当前译文】\n{current_translation}")

    return system_prompt, "\n\n".join(sections)


def _parse_optimize_json(raw_text: str) -> dict:
    text = raw_text.strip()
    text = re.sub(r"^```(?:json)?\s*", "", text)
    text = re.sub(r"\s*```$", "", text).strip()

    start, end = text.find("{"), text.rfind("}")
    if start == -1 or end == -1 or end <= start:
        raise OptimizeError(f"输出中找不到 JSON 对象：{text[:200]}")

    try:
        data = json.loads(text[start:end + 1])
    except json.JSONDecodeError as e:
        raise OptimizeError(f"JSON 解析失败：{e}") from e

    optimized = data.get("optimized")
    if not isinstance(optimized, str) or not optimized.strip():
        raise OptimizeError("JSON 缺少 optimized 字段或内容为空")

    change_note = data.get("change_note")
    return {
        "optimized": optimized.strip(),
        "change_note": str(change_note or "").strip(),
    }
