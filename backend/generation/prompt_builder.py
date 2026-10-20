"""
generation/prompt_builder.py

核心文件 · 按优先级组装最终 prompt，同时处理术语冲突的插槽标记指令
对照文档：
    小通 · 后端文件总览清单.docx → 2.3 节 Prompt 组装优先级
                                  → 模块3 · prompt_builder.py（复杂度：高，唯一高复杂度文件）
    weight-mapping.json          → pipeline（三层：术语/句法/校验）
                                  → csi_strategy_taxonomy（插槽候选的策略标注要求）
    本轮讨论定案（2026-09-04）    → 问题一：插槽用类XML标签输出

===========================================================================
Prompt 组装优先级（后端清单 2.3 节，已定案，不是本文件自行决定的顺序）：
    1. 临时偏好框（最高优先级，自由文本直接进 prompt，不做结构化解析）
    2. 决策权重滑块（readability 等维度的三档指令）
    3. 风格指南（tone/formality 与滑块冲突时让位；term_rules 不参与此优先级链，
       走术语层单独处理；audience 是背景信息，始终生效，不与前两者冲突）
    4. 术语层查库结果（约束性最强，硬编码进 prompt 的确定译法或冲突插槽，
       不是"风格"层面的博弈对象——放在提示词里的位置靠后，不代表优先级低，
       只是因为前三者是"怎么说"，这一条是"必须用哪个词"，性质不同）
===========================================================================

职责边界：
- 本模块只组装 prompt 文本，不调用模型（那是 qwen_client.py），
  不解析模型输出（那是 output_parser.py）
- 术语层的双库查询判定结果（QueryResult）由 glossary_query.py /
  csi_fallback.py 产出，本模块只消费，不重新判断
- 本模块要求模型在冲突词条处输出 <slot> XML 标记；对于单一命中/未命中的词，
  不需要模型输出任何标记——直接把确定译法或 fallback 指令写进约束里，
  模型只需要老老实实照做，不需要在输出里对这些词做任何标注
"""

from dataclasses import dataclass, field
from typing import Optional

from terminology.glossary_query import QueryResult, MatchOutcome
from terminology.csi_fallback import FallbackInstruction


# ---------------------------------------------------------------------------
# 句法层三档指令（对照 weight-mapping.json pipeline[1] syntax.logic.instructions）
# 与 csi_fallback.py 同样的原则：原样保留 weight-mapping.json 的定案文本，
# 不重新措辞，避免长期维护后与 json 文件本身逐渐漂移不一致。
# ---------------------------------------------------------------------------
_SYNTAX_INSTRUCTIONS: dict[str, dict[str, str]] = {
    "low": {
        "zh": "容许贴近原文结构的书面化、偏长表达",
        "en": "Allow more literary, source-structure-hugging, longer sentence forms.",
    },
    "mid": {
        "zh": "语法自然、避免翻译腔，不强制拆句",
        "en": "Keep grammar natural and free of translationese; splitting sentences is not required.",
    },
    "high": {
        "zh": "优先短句、口语节奏，长句拆分，避免嵌套从句",
        "en": "Prefer short sentences and a conversational rhythm; split long sentences; avoid nested clauses.",
    },
}


@dataclass
class StyleGuide:
    """
    对照前端 v0.5.0 风格指南板块字段：tone / formality / audience / term_rules
    这里的字段形状直接对齐 style/style_guide_service.py（模块7）将来读出来的数据，
    prompt_builder.py 不关心这份数据是从数据库读的还是测试时手写的。

    term_rules 特意不在这个 dataclass 里出现——后端清单 2.3 节明确写了
    "term_rules 单独走术语层，不参与此优先级链"，所以 term_rules 不应该
    出现在风格指南的 prompt 组装函数里，而是通过 QueryResult 那条路径进来。
    这不是遗漏，是刻意的边界划分。
    """
    tone: Optional[str] = None          # "formal" | "neutral" | "casual"
    formality: Optional[str] = None     # "low" | "mid" | "high"
    audience: Optional[str] = None      # 自由文本，背景信息，始终生效


@dataclass
class WeightBands:
    """
    决策权重滑块的三档值，只取 prompt_builder 需要的两个维度：
    - readability 直接对应句法层指令
    - cultural 用于术语未命中时的 fallback（但 fallback 指令本身已经在
      csi_fallback.py 算好了，这里只是要拿到 band 做逻辑判断用，不重复算）
    community / official / risk 三个维度不在这里出现——它们驱动的是
    post_generation_check 层（校验层），不参与"生成"这次调用的 prompt 组装，
    对照 weight-mapping.json pipeline[2] 的 governs_dimensions 说明。
    """
    cultural: str    # "low" | "mid" | "high"
    readability: str


@dataclass
class TermSlot:
    """一个待处理的术语位置——可能是需要冲突插槽的词，也可能是未命中要走 fallback 的词"""
    source_term: str
    query_result: QueryResult
    fallback_instruction: Optional[FallbackInstruction] = None  # 仅 NO_MATCH 时有值


@dataclass
class PromptBuildInput:
    """
    组装 prompt 需要的全部输入，orchestrator.py 负责把各模块的输出
    汇总成这个形状传进来——prompt_builder.py 本身不去别处取数据。
    """
    source_text: str
    term_slots: list[TermSlot] = field(default_factory=list)
    weight_bands: Optional[WeightBands] = None
    style_guide: Optional[StyleGuide] = None
    temp_preference: Optional[str] = None  # 临时偏好框自由文本，未结构化解析
    lang: str = "zh"  # 组装出的指令用中文还是英文措辞（对照 weight-mapping.json 双语字段）


def build_prompt(input_data: PromptBuildInput) -> tuple[str, str]:
    """
    组装最终 prompt，返回 (system_prompt, user_prompt)。

    system_prompt：模型的角色设定 + 输出格式硬性要求（含插槽 XML 格式说明），
                    这部分内容基本固定，不随每次请求变化太多。
    user_prompt：   按优先级组装的具体指令 + 原文，每次请求都不同。

    这样拆分是因为：system_prompt 描述"你是谁、必须遵守什么规则"，
    user_prompt 描述"这次具体要做什么"——把格式要求放 system 而不是每次
    都在 user 里重复一遍插槽格式说明，可以让 user_prompt 更聚焦在
    "这次的原文和约束是什么"，也符合大多数模型 API 对 system/user 分工的预期用法。
    """
    system_prompt = _build_system_prompt(input_data.lang)
    user_prompt = _build_user_prompt(input_data)
    return system_prompt, user_prompt


def _build_system_prompt(lang: str) -> str:
    """
    系统提示词：角色设定 + 插槽 XML 格式的硬性说明。
    插槽格式对照本轮讨论定案（问题一），三个字段 text / rationale 是必需的，
    strategy 必须是 conservation 或 substitution 二选一
    （对照 weight-mapping.json csi_strategy_taxonomy，禁止使用旧的
    异化/归化/混合/社群标签，这一条在这里也要求模型遵守）。
    """
    if lang == "en":
        return (
            "You are a professional translator for cultural localization, working within "
            "the Xiaotong platform. Follow the constraints given in the user message exactly "
            "— glossary terms are hard constraints, not stylistic suggestions.\n\n"
            "For any term marked as CONFLICTING in the constraints, you must NOT pick one "
            "candidate yourself. Instead, output an inline slot at that exact position using "
            "this exact XML format, with no other text inside the slot:\n\n"
            "<slot id=\"SLOT_ID\">\n"
            "  <candidate strategy=\"conservation\" source=\"SOURCE_REF\">\n"
            "    <text>candidate translation text</text>\n"
            "    <rationale>one sentence on what this specific treatment does to this term</rationale>\n"
            "  </candidate>\n"
            "  <candidate strategy=\"substitution\" source=\"SOURCE_REF\">\n"
            "    <text>candidate translation text</text>\n"
            "    <rationale>one sentence on what this specific treatment does to this term</rationale>\n"
            "  </candidate>\n"
            "</slot>\n\n"
            "strategy must be exactly \"conservation\" or \"substitution\" — do not use any other "
            "label (no \"foreignizing\", \"domesticating\", \"hybrid\", or \"community\"). "
            "Every conflicting term must produce exactly one <slot> with exactly the candidates "
            "given in the constraints — do not invent additional candidates and do not drop one. "
            "For all other terms (single match, or no-match with fallback instructions given), "
            "translate them directly inline as normal text — do not wrap them in any tag.\n\n"
            "Two hard output rules:\n"
            "1. The whole output must be 100% English — render EVERY clause of the source text; "
            "leaving any Chinese fragment untranslated is a failure.\n"
            "2. Write each sentence ONCE: put the <slot> at the term's position inside the "
            "sentence; never repeat the same clause or the term's rendering outside the slot; "
            "never output the sentence twice (with and without the slot).\n"
            "3. The <slot> replaces ONLY the term itself — read the candidate text carefully: "
            "if it already begins with an article (the/a/an), do NOT add another article "
            "before the slot; do not write \"the the\" or duplicated words around a slot."
        )
    return (
        "你是小通平台上的专业文化本地化译者。严格遵守用户消息中给出的约束——"
        "术语库译法是硬约束，不是风格建议。\n\n"
        "对于约束中标注为「冲突」的术语，你不能自己选定一个译法，而必须在该词所在的"
        "确切位置，用以下精确的 XML 格式输出一个行内插槽，插槽内不要有任何其他文字：\n\n"
        "<slot id=\"SLOT_ID\">\n"
        "  <candidate strategy=\"conservation\" source=\"来源标识\">\n"
        "    <text>候选译文</text>\n"
        "    <rationale>一句话说明这个具体处理对该词条做了什么</rationale>\n"
        "  </candidate>\n"
        "  <candidate strategy=\"substitution\" source=\"来源标识\">\n"
        "    <text>候选译文</text>\n"
        "    <rationale>一句话说明这个具体处理对该词条做了什么</rationale>\n"
        "  </candidate>\n"
        "</slot>\n\n"
        "strategy 必须严格是 \"conservation\" 或 \"substitution\" 二者之一——不要使用"
        "「异化」「归化」「混合」「社群」等其他标签。每个冲突词条必须产出恰好一个 <slot>，"
        "候选内容必须严格使用约束中给出的候选，不要自行编造新候选，也不要遗漏任何一个。"
        "对于所有其他术语（单一命中，或未命中但已给出 fallback 处理指令的），"
        "直接按要求翻译成正常文本嵌入句中即可，不要用任何标签包裹。\n\n"
        "两条输出硬规则：\n"
        "1. 整个输出必须 100% 是英文——原文的每一个分句都必须翻译到位，"
        "任何中文片段残留在输出中都视为失败。\n"
        "2. 每句话只写一遍：把 <slot> 放在术语在句中的位置；slot 之外的正文不得"
        "再复述该术语的译法，也不得把同一句话输出两遍（带 slot 一遍、不带又一遍）。\n"
        "3. <slot> 只替换术语本身——仔细看候选文本：如果候选译法已经以冠词（the/a/an）"
        "开头，slot 前面不要再加冠词；slot 前后不得出现 \"the the\" 或任何重复单词。"
    )


def _build_user_prompt(input_data: PromptBuildInput) -> str:
    """
    按后端清单 2.3 节定案的优先级顺序，依次拼装以下几段：
        1. 临时偏好
        2. 权重滑块（句法层指令）
        3. 风格指南（tone/formality 让位于滑块；audience 始终生效）
        4. 术语约束（单一命中的确定译法 / 冲突插槽指令 / 未命中 fallback 指令）
        5. 原文

    每一段用清晰的分隔标题隔开，方便模型（也方便人工 debug 时读 prompt 日志）
    一眼看出这几类信号各自的边界，不是混在一段话里让模型自己猜权重。
    """
    lang = input_data.lang
    sections: list[str] = []

    # ---- 优先级1：临时偏好（最高优先级）----
    if input_data.temp_preference:
        header = "本次临时偏好（最高优先级，若与下方其他要求冲突，以此为准）" if lang == "zh" \
            else "Temporary preference for this request (highest priority — overrides anything below if conflicting)"
        sections.append(f"【{header}】\n{input_data.temp_preference}")

    # ---- 优先级2：权重滑块（句法层）----
    if input_data.weight_bands:
        readability_instruction = _SYNTAX_INSTRUCTIONS[input_data.weight_bands.readability][lang]
        header = "句子结构要求" if lang == "zh" else "Sentence structure requirement"
        sections.append(f"【{header}】\n{readability_instruction}")

    # ---- 优先级3：风格指南（tone/formality 会被滑块覆盖同类信号，
    #      但这里没有"同类信号"的冲突检测逻辑——readability 和 tone/formality
    #      本来就是不同维度，不存在直接互斥的字段级冲突，所以两段都原样输出，
    #      "让位"体现在指令的语义层面由模型自行权衡，而不是本函数删掉某一段。
    #      这是刻意的设计：prompt_builder.py 不做语义冲突检测，那超出了它的
    #      职责范围，交给模型在措辞上自己判断孰轻孰重。）----
    if input_data.style_guide:
        style_lines = []
        sg = input_data.style_guide
        if sg.tone:
            tone_label = {"formal": "正式", "neutral": "中性", "casual": "口语化"}.get(sg.tone, sg.tone) \
                if lang == "zh" else sg.tone
            style_lines.append(f"{'语气' if lang == 'zh' else 'Tone'}: {tone_label}")
        if sg.formality:
            style_lines.append(f"{'正式度' if lang == 'zh' else 'Formality'}: {sg.formality}")
        if sg.audience:
            style_lines.append(f"{'受众' if lang == 'zh' else 'Audience'}: {sg.audience}")
        if style_lines:
            header = "风格指南（项目级默认规则）" if lang == "zh" else "Style guide (project-level defaults)"
            sections.append(f"【{header}】\n" + "\n".join(style_lines))

    # ---- 优先级4：术语约束（硬约束，单独一段，逐词列出）----
    if input_data.term_slots:
        term_lines = [_build_term_constraint_line(slot, lang) for slot in input_data.term_slots]
        header = "术语约束（硬约束，必须严格遵守）" if lang == "zh" else "Terminology constraints (hard constraints, must follow exactly)"
        sections.append(f"【{header}】\n" + "\n".join(term_lines))

    # ---- 翻译方向（2026-09-07 平台接入改动）----
    # 小通六个门类均为「出海」场景（对照 schema.sql categories 全部注释），
    # 翻译方向固定为中文 → 英文。原实现未显式声明方向，模型在
    # 「术语约束给的是英文译法、正文其余部分」之间自行摇摆，实测出现过
    # 译文主体保留中文的半成品输出，这里补一行硬性方向声明。
    if lang == "zh":
        sections.append("【翻译方向】\n将原文完整翻译成英文（下方术语约束给出的译法即为目标语译法，除插槽外必须整句成文）。输出必须 100% 为英文，原文每个分句都要翻译到位，不允许残留任何中文片段。")
    else:
        sections.append(
            "Translation direction:\nTranslate the entire source text into English "
            "(the translations given in the terminology constraints below are already "
            "target-language renderings; the whole output must read as one English passage, slots excepted)."
        )

    # ---- 原文 ----
    header = "待翻译原文" if lang == "zh" else "Source text to translate"
    sections.append(f"【{header}】\n{input_data.source_text}")

    return "\n\n".join(sections)


def _build_term_constraint_line(slot: TermSlot, lang: str) -> str:
    """
    单条术语约束的文本行，按 QueryResult.outcome 分三种情况措辞：
    - SINGLE_OR_CONSISTENT：直接给确定译法，要求模型照用，不留任何选择空间
    - CONFLICTING：给出两个候选及来源，明确要求模型在该词位置输出 <slot> XML
      （具体格式已在 system_prompt 里统一说明，这里只需要点名"这个词需要插槽"
      并把候选内容列清楚，避免模型自己编候选）
    - NO_MATCH：使用 csi_fallback.py 算好的三档指令文本
    """
    qr = slot.query_result

    if qr.outcome == MatchOutcome.SINGLE_OR_CONSISTENT:
        if lang == "en":
            return (
                f"- \"{qr.source_term}\" → must translate as \"{qr.resolved_translation}\" "
                f"(source: {qr.resolved_source_ref}). Do not deviate, do not use a <slot>."
            )
        return (
            f"- 「{qr.source_term}」→ 必须译为「{qr.resolved_translation}」"
            f"（来源：{qr.resolved_source_ref}）。不得更改，不需要使用 <slot>。"
        )

    if qr.outcome == MatchOutcome.CONFLICTING:
        candidates_desc = "; ".join(
            f"{c.text} ({c.source_ref})" for c in qr.conflicting_candidates
        )
        if lang == "en":
            return (
                f"- \"{qr.source_term}\" → CONFLICTING, use a <slot id=\"...\"> at this exact "
                f"position with these two candidates as the <text> content, each under the "
                f"correct strategy: {candidates_desc}. You decide which candidate is "
                f"conservation and which is substitution based on how each treats the term "
                f"(see system instructions), and write the rationale yourself."
            )
        return (
            f"- 「{qr.source_term}」→ 冲突，需要在该词确切位置使用 <slot id=\"...\">，"
            f"以下两个候选作为 <text> 内容，各自归入正确的 strategy："
            f"{candidates_desc}。请依据每个候选具体的处理方式判断其属于 conservation "
            f"还是 substitution（参见系统说明），并自行撰写理由。"
        )

    # NO_MATCH
    if slot.fallback_instruction is None:
        # 理论上不应发生：NO_MATCH 必然对应一条 fallback_instruction，
        # 这里防御性地给出提示而不是静默跳过，方便及早发现 orchestrator.py
        # 组装 term_slots 时的遗漏
        if lang == "en":
            return f"- \"{qr.source_term}\" → no glossary match, no fallback instruction provided (this is likely a bug upstream)."
        return f"- 「{qr.source_term}」→ 未命中术语库，且未提供 fallback 指令（这很可能是上游组装时的遗漏，请检查）。"

    if lang == "en":
        return f"- \"{qr.source_term}\" → not in glossary; handle per: {slot.fallback_instruction.instruction_text}"
    return f"- 「{qr.source_term}」→ 未命中术语库；请按以下原则处理：{slot.fallback_instruction.instruction_text}"
