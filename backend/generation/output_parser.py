"""
generation/output_parser.py

解析模型输出，识别 <slot> XML 插槽标记，转换为前端 candidateState 需要的数据结构
对照文档：
    小通 · 后端文件总览清单.docx → 模块3 · output_parser.py（复杂度：中）
    本轮讨论定案（2026-09-04）    → 问题一：插槽用类XML标签输出
    xiaotong-v0_5_0.html         → messageStore.candidateState.conflictSlots 的形状
                                    （slotId / options[].text / strategy / rationale_zh /
                                    rationale_en / sourceRef_zh / sourceRef_en）

职责边界：
- 只负责"从模型返回的一整段文本里，把 <slot> 标记抠出来解析、剩余正文原样保留"
- 不判断插槽内容对不对（比如候选是否真的匹配 prompt_builder.py 传入的术语库
  候选）——这种一致性校验属于 orchestrator.py 的职责，output_parser.py 只负责
  "这段文本能不能被正确解析成结构化数据"，不负责"解析出来的内容是否符合预期"
- 不生成 rationale 的英文翻译——模型只用一种语言（由 prompt_builder.py 的 lang
  参数决定）输出 rationale，中英双语字段的另一侧留空，由更上层的翻译/双语生成
  流程另行处理（这是当前版本的已知简化，不是遗漏，理由见下方 ParsedSlot 的注释）
"""

import re
import uuid
from dataclasses import dataclass, field
from html import escape as html_escape


class SlotParseError(Exception):
    """
    插槽解析失败时抛出，携带足够信息供 orchestrator.py 决定要不要
    用同一个 prompt 重新请求模型一次（这是"内容格式问题"的重试，
    跟 qwen_client.py 里"网络层面"的重试是两回事，不应该在 output_parser.py
    内部自动重试——重试与否、要不要换 prompt 措辞，是更上层的决策）。
    """
    def __init__(self, message: str, raw_text: str):
        super().__init__(message)
        self.raw_text = raw_text


@dataclass
class ParsedCandidate:
    """
    单个候选，直接对齐前端 conflictSlots[].options[] 的字段形状。
    注意：rationale 这里只有一份（不分 zh/en），因为模型按 prompt_builder.py
    指定的单一语言输出——前端需要的 rationale_zh / rationale_en 双语字段，
    在当前实现里由 orchestrator.py 决定：如果当次请求语言是 zh，就把这份
    内容填进 rationale_zh，rationale_en 留空由后续翻译流程补齐（或反之）。
    这个"单语言输出、按需翻译"的简化是合理的起点，不是本模块该解决的问题——
    真要两种语言都地道，应该是各自单独生成或走翻译服务，而不是简单机翻，
    这已经超出 output_parser.py"解析"这个职责范围。
    """
    id: str                  # 前端 options[].id，本模块生成短唯一标识（非模型输出）
    text: str
    strategy: str             # "conservation" | "substitution"
    source: str                # 对照 prompt_builder.py 传入的 source_ref
    rationale: str
    is_default: bool = False   # 对照前端 options[].default；由 orchestrator.py 后续
                                # 按"项目库优先"规则决定，本模块解析阶段不判断，
                                # 统一先给 False，避免在解析阶段掺入业务规则判断


@dataclass
class ParsedSlot:
    """对齐前端 conflictSlots[] 的单个插槽"""
    slot_id: str
    candidates: list[ParsedCandidate] = field(default_factory=list)


@dataclass
class ParseResult:
    """
    整体解析结果：
        plain_html   —— 抠除插槽标记后的正文，插槽位置替换为
                         `<span class="conflict-slot" data-slot-id="...">占位文本</span>`，
                         与前端 translatedHtml 里的插槽占位格式完全一致
                         （见 xiaotong-v0_5_0.html renderConflictCandidates 的
                         正则替换逻辑：`<span class="conflict-slot" data-slot-id="...">[^<]*</span>`），
                         这样 orchestrator.py 拼出来的数据可以原样交给前端，
                         不需要再转换一次格式。
        slots        —— 解析出的插槽结构化数据列表
    """
    plain_html: str
    slots: list[ParsedSlot] = field(default_factory=list)


# 匹配一个完整的 <slot id="...">...</slot> 块（含内部所有 candidate）
_SLOT_BLOCK_RE = re.compile(
    r'<slot\s+id="([^"]+)"\s*>(.*?)</slot>',
    re.DOTALL,
)
# 匹配 slot 内部的单个 <candidate strategy="..." source="...">...</candidate>
_CANDIDATE_BLOCK_RE = re.compile(
    r'<candidate\s+strategy="([^"]+)"\s+source="([^"]*)"\s*>(.*?)</candidate>',
    re.DOTALL,
)
_TEXT_TAG_RE = re.compile(r'<text>(.*?)</text>', re.DOTALL)
_RATIONALE_TAG_RE = re.compile(r'<rationale>(.*?)</rationale>', re.DOTALL)

_VALID_STRATEGIES = {"conservation", "substitution"}


def parse_model_output(raw_text: str) -> ParseResult:
    """
    解析模型输出的完整流程：
        1. 找出所有 <slot>...</slot> 块
        2. 每个 slot 块内部解析出 candidate 列表（含 strategy/source/text/rationale）
        3. 把原文中每个 slot 块替换成前端占位 span，得到 plain_html
        4. 校验：candidate 的 strategy 必须是合法值，每个 slot 至少要有 1 个 candidate
           （理论上应该恰好 2 个，但只校验"至少1个"——恰好2个的业务规则校验交给
           orchestrator.py，因为"该不该拒收只有1个候选的插槽"是业务判断，
           不是"这段文本能不能被解析"这个纯技术问题，边界要分清楚）

    抛出：SlotParseError，当：
        - 存在格式明显损坏、无法用正则提取出 candidate 内容的 slot 块
        - candidate 的 strategy 字段不是 conservation/substitution 之一
        （文本里完全没有 <slot> 标签不算错误——这是正常情况，代表这段译文
        没有遇到冲突，此时 slots 返回空列表，plain_html 就是原文本身）
    """
    slots: list[ParsedSlot] = []
    parse_errors: list[str] = []

    def _replace_slot(match: re.Match) -> str:
        slot_id_from_model = match.group(1)
        slot_inner = match.group(2)

        candidates = _parse_candidates(slot_inner, slot_id_from_model, parse_errors)
        if candidates:
            slots.append(ParsedSlot(slot_id=slot_id_from_model, candidates=candidates))

        # 占位文本用第一个候选的文本（如果解析失败则用空字符串），
        # 与前端逻辑一致：占位 span 的文字内容不重要，前端渲染时会用
        # buildConflictSlotHtml() 整个替换掉这个 span 的内容，这里的占位文字
        # 只是为了让 plain_html 在"还没被前端二次渲染前"读起来不突兀
        placeholder_text = candidates[0].text if candidates else ""
        return f'<span class="conflict-slot" data-slot-id="{html_escape(slot_id_from_model)}">{html_escape(placeholder_text)}</span>'

    plain_html = _SLOT_BLOCK_RE.sub(_replace_slot, raw_text)

    if parse_errors:
        raise SlotParseError(
            "模型输出的插槽格式存在问题，共 %d 处：%s" % (len(parse_errors), "; ".join(parse_errors)),
            raw_text=raw_text,
        )

    return ParseResult(plain_html=plain_html, slots=slots)


def _parse_candidates(
    slot_inner: str, slot_id: str, parse_errors: list[str]
) -> list[ParsedCandidate]:
    """解析单个 slot 内部的所有 candidate 块，把发现的问题追加进 parse_errors 而不是立刻抛出——
    这样一次解析能把这段文本里所有插槽的问题一次性收集完，不用因为第一个插槽
    出错就中断，让调用方（orchestrator.py）能看到完整的问题清单，一次性决定
    要不要整段重新生成，而不是发现一个错误、重试、又发现下一个错误、再重试。
    """
    candidates: list[ParsedCandidate] = []

    for cand_match in _CANDIDATE_BLOCK_RE.finditer(slot_inner):
        strategy, source, cand_inner = cand_match.groups()

        if strategy not in _VALID_STRATEGIES:
            parse_errors.append(
                f'slot "{slot_id}" 中出现非法 strategy 值 "{strategy}"'
                f'（必须是 conservation 或 substitution）'
            )
            continue

        text_match = _TEXT_TAG_RE.search(cand_inner)
        rationale_match = _RATIONALE_TAG_RE.search(cand_inner)

        if not text_match:
            parse_errors.append(f'slot "{slot_id}" 的一个 candidate 缺少 <text> 内容')
            continue

        candidates.append(
            ParsedCandidate(
                id=_generate_candidate_id(),
                text=text_match.group(1).strip(),
                strategy=strategy,
                source=source,
                rationale=rationale_match.group(1).strip() if rationale_match else "",
            )
        )

    if not candidates:
        parse_errors.append(f'slot "{slot_id}" 未能解析出任何有效 candidate')

    return candidates


def _generate_candidate_id() -> str:
    """
    生成短唯一标识，对齐前端 options[].id（前端演示数据里用的是 "c1"/"c2" 这种
    简短标识，这里改用 uuid 前 8 位——原因是真实场景下候选 id 需要在多轮
    编辑/持久化后仍然唯一，不能依赖"这个 slot 内第几个候选"这种位置编号，
    否则前端如果对某个候选做了持久化选择记录，位置编号一旦因为重新生成而
    变化，记录就会错位。uuid 前缀足够短，不会让前端 HTML 属性变得太臃肿。
    """
    return uuid.uuid4().hex[:8]
