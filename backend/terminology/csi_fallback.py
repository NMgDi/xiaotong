"""
terminology/csi_fallback.py

术语层 · 未命中分支：按文化保真度（cultural）三档处理文化负载词
对照文档：weight-mapping.json → pipeline[0].logic.step_2_outcomes → condition: "no_match"
                              → fallback_instructions.{low,mid,high}

职责边界：
- 只在 glossary_query.py 返回 MatchOutcome.NO_MATCH 时被调用
- 本模块不判断"这个词是不是文化负载词"——glossary_query.py 已经确定两库
  都未命中，此处直接假定调用方传入的词需要走 fallback 处理
- 本模块不调用模型，只是把 weight-mapping.json 里已经写死的三档中文/英文
  指令原样取出，包装成 prompt_builder.py 能直接拼进 prompt 的格式
- 这里的指令文本是"人类可读的自然语言指令"，不是插槽 XML——因为未命中场景
  根本没有"候选"可言，模型只是被要求按某种原则自由处理这个词，不需要
  也不应该在这里插入 <slot> 标记（那是留给"确实存在候选、需要人工选"的
  conflicting_match 场景专用的）
"""

from dataclasses import dataclass
from enum import Enum


class CulturalBand(str, Enum):
    """对照 weight-mapping.json dimension_bands，仅取术语层 fallback 用到的三档"""
    LOW = "low"
    MID = "mid"
    HIGH = "high"


# 直接对照 weight-mapping.json → pipeline[0].logic.step_2_outcomes
# → condition:"no_match" → fallback_instructions
# 这里原样保留中英双语，不做任何改写——weight-mapping.json 是已定案的
# 唯一真理来源（source of truth），本模块只是把它从 JSON 结构转成 Python 可用的形式，
# 不重新措辞，避免两处文本长期维护后逐渐漂移不一致。
_FALLBACK_INSTRUCTIONS: dict[CulturalBand, dict[str, str]] = {
    CulturalBand.LOW: {
        "zh": "用目标文化里功能对等的概念替换原文化专属项，弱化/省略难以自然融入的文化符号，不引入需额外解释的陌生概念",
        "en": "Substitute with a functionally equivalent target-culture concept; downplay or omit culture-specific symbols that don't naturally fit; avoid introducing unfamiliar concepts that need extra explanation.",
    },
    CulturalBand.MID: {
        "zh": "保留文化符号核心语义，允许适度归化提升自然度，避免生僻音译",
        "en": "Preserve the core meaning of the cultural symbol; allow moderate domestication for naturalness; avoid obscure transliteration.",
    },
    CulturalBand.HIGH: {
        "zh": "尽量保留文化元素具体所指（制度/称谓/意象），优先音译或直译，不用目标文化对等物替换",
        "en": "Preserve the specific referent of the cultural element (institution/title/imagery) as much as possible; prefer transliteration or literal translation; do not substitute with a target-culture equivalent.",
    },
}


@dataclass
class FallbackInstruction:
    """
    单个未命中词条的处理指令，prompt_builder.py 拿到这个之后，
    直接把 instruction_text 塞进 prompt 里该词条对应的位置即可，
    不需要再理解 band 是怎么来的。
    """
    source_term: str
    band: CulturalBand
    instruction_text: str  # 按 lang 选定语言后的最终指令文本


def get_fallback_instruction(
    source_term: str, cultural_value: int, lang: str = "zh"
) -> FallbackInstruction:
    """
    参数：
        source_term:    未命中的原文词
        cultural_value: 文化保真度滑块的原始数值（0-100），不是三档标签——
                         由本函数统一做值→档位的换算，与前端 valueToBand() 的
                         档位边界保持一致（<=35 low, <=65 mid, else high），
                         避免前后端各自实现一套换算逻辑、未来滑块边界调整时
                         只改了一边导致前后端不一致。
        lang:           "zh" 或 "en"，对照 weight-mapping.json 的双语字段

    返回：FallbackInstruction，可直接被 prompt_builder.py 使用
    """
    band = _value_to_band(cultural_value)
    lang_key = "en" if lang == "en" else "zh"
    instruction_text = _FALLBACK_INSTRUCTIONS[band][lang_key]

    return FallbackInstruction(
        source_term=source_term,
        band=band,
        instruction_text=instruction_text,
    )


def _value_to_band(value: int) -> CulturalBand:
    """
    与前端 xiaotong-v0_5_0.html 的 valueToBand() 保持完全一致的边界判断：
        v <= 35  → low
        v <= 65  → mid
        else     → high
    （前端注释解释了 31-39 / 61-69 这两段空隙按最近档位就近归类，
    这里原样照搬同一套边界，不是巧合——前后端对同一个滑块数值的
    档位判断必须一致，否则用户在前端看到的档位跟后端实际执行的档位
    可能对不上。）
    """
    if value <= 35:
        return CulturalBand.LOW
    if value <= 65:
        return CulturalBand.MID
    return CulturalBand.HIGH
