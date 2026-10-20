"""
terminology/glossary_query.py

术语层 · 步骤1-2：双库查询 + 结果判定
对照文档：weight-mapping.json → pipeline[0] (layer: terminology)
         glossary-schema.json → entry_types.term

职责边界（明确不做的事，避免未来误加逻辑）：
- 不做语义/向量检索——那是 retrieval.py 的职责（pgvector，待另行设计检索策略）
- 不做未命中后的文化保真度 fallback 处理——那是 csi_fallback.py 的职责
- 不生成插槽 XML 标记——那是 prompt_builder.py 的职责，本模块只产出结构化的
  QueryResult，prompt_builder.py 消费这个结果后再决定怎么塞进 prompt

本模块是纯代码逻辑，不调用任何模型，这也是为什么它被排在开发优先级第一位——
可以独立于 qwen_client.py 单独写单元测试。
"""

from dataclasses import dataclass, field
from enum import Enum
from typing import Optional


class MatchOutcome(str, Enum):
    """对照 weight-mapping.json step_2_outcomes 的三种 condition"""
    SINGLE_OR_CONSISTENT = "single_match_or_consistent_match"
    CONFLICTING = "conflicting_match"
    NO_MATCH = "no_match"


@dataclass
class GlossaryTranslation:
    """对照 glossary-schema.json term.fields.translations 的单条候选"""
    text: str
    source_ref: str          # 如 "project_glossary" / "xiaotong_shared_glossary"
    is_primary: bool = False


@dataclass
class GlossaryEntry:
    """
    对照 glossary-schema.json entry_types.term
    这里只取查询判定需要的字段子集，不是完整 schema 的镜像——
    完整字段（context_examples / notes / forbidden_translations 等）
    在展示层（前端 termGlossary）才需要，查询判定阶段不关心。
    """
    id: str
    source_term: str
    category: str
    status: str  # "confirmed" | "pending_decision"
    translations: list[GlossaryTranslation] = field(default_factory=list)
    definition: str = ""

    @property
    def primary_translation(self) -> Optional[GlossaryTranslation]:
        """confirmed 状态下取 is_primary 的那条；没标 primary 时退而取第一条。"""
        for t in self.translations:
            if t.is_primary:
                return t
        return self.translations[0] if self.translations else None


@dataclass
class QueryResult:
    """
    术语查询的最终判定结果，是本模块唯一对外输出的形状。
    prompt_builder.py 只需要认得这个 dataclass，不需要知道双库查询的细节。
    """
    source_term: str
    outcome: MatchOutcome
    # SINGLE_OR_CONSISTENT 时：唯一确定译法
    resolved_translation: Optional[str] = None
    resolved_source_ref: Optional[str] = None
    # CONFLICTING 时：两个库各自的候选（供后续 prompt_builder 生成
    # <slot> 插槽 + 调用模型补 CSI 策略与理由——本模块不产出 strategy/rationale，
    # 那需要模型判断，不是纯代码能给出的）
    conflicting_candidates: list[GlossaryTranslation] = field(default_factory=list)
    # NO_MATCH 时：无内容，转交 csi_fallback.py 处理


def query_glossaries(
    source_term: str,
    project_glossary: dict[str, GlossaryEntry],
    shared_glossary: dict[str, GlossaryEntry],
) -> QueryResult:
    """
    并行查询项目库与小通通用库，二者同权重、无主次之分
    （glossary-schema.json shared_glossary._comment 明确要求同权重并行查询）。

    参数用 dict[source_term -> GlossaryEntry] 简化查找，真实接入 pgvector 后，
    这里的查找方式会替换成检索调用，但函数签名与返回值形状不需要变——
    orchestrator.py 不关心底层是字典查找还是向量检索。
    """
    project_entry = project_glossary.get(source_term)
    shared_entry = shared_glossary.get(source_term)

    # ---- 情况一：两库都未命中 ----
    if project_entry is None and shared_entry is None:
        return QueryResult(source_term=source_term, outcome=MatchOutcome.NO_MATCH)

    # ---- 情况二：仅一库命中 ----
    if project_entry is not None and shared_entry is None:
        return _single_source_result(source_term, project_entry, "project_glossary")
    if shared_entry is not None and project_entry is None:
        return _single_source_result(source_term, shared_entry, "xiaotong_shared_glossary")

    # ---- 情况三：两库都命中，需要比对译法是否一致 ----
    return _resolve_dual_match(source_term, project_entry, shared_entry)


def _single_source_result(
    source_term: str, entry: GlossaryEntry, source_ref: str
) -> QueryResult:
    """
    单库命中的场景。注意：即使只有一库命中，若该库词条本身处于
    pending_decision 状态（同一术语内部就有多个未裁决候选，见
    glossary-schema.json term.fields.status 说明），也应该走冲突分支，
    而不是直接当作"确定译法"硬用——这是本次实现时补上的一个边界情况，
    weight-mapping.json 的 step_2_outcomes 只讨论了"两库比对"层面的冲突，
    没有覆盖"单库内部本身未裁决"这个情况，这里按同样的
    human_handoff_principle 精神处理：未裁决就不擅自选。
    """
    if entry.status == "pending_decision":
        return QueryResult(
            source_term=source_term,
            outcome=MatchOutcome.CONFLICTING,
            conflicting_candidates=[
                GlossaryTranslation(text=t.text, source_ref=source_ref, is_primary=t.is_primary)
                for t in entry.translations
            ],
        )

    primary = entry.primary_translation
    return QueryResult(
        source_term=source_term,
        outcome=MatchOutcome.SINGLE_OR_CONSISTENT,
        resolved_translation=primary.text if primary else None,
        resolved_source_ref=source_ref,
    )


def _resolve_dual_match(
    source_term: str, project_entry: GlossaryEntry, shared_entry: GlossaryEntry
) -> QueryResult:
    """两库都命中时的比对逻辑。"""
    # 任一库内部本身未裁决 → 直接视为冲突，不需要再比对另一库
    if project_entry.status == "pending_decision" or shared_entry.status == "pending_decision":
        candidates = []
        for entry, ref in ((project_entry, "project_glossary"), (shared_entry, "xiaotong_shared_glossary")):
            for t in entry.translations:
                candidates.append(GlossaryTranslation(text=t.text, source_ref=ref, is_primary=t.is_primary))
        return QueryResult(
            source_term=source_term,
            outcome=MatchOutcome.CONFLICTING,
            conflicting_candidates=candidates,
        )

    project_primary = project_entry.primary_translation
    shared_primary = shared_entry.primary_translation

    project_text = project_primary.text if project_primary else None
    shared_text = shared_primary.text if shared_primary else None

    if project_text is not None and project_text == shared_text:
        # 两库译法一致 → single_match_or_consistent_match，
        # 来源标注两个库都命中（前端展示时可以选择只显示项目库，
        # 但数据层如实记录两者都命中，不丢信息）
        return QueryResult(
            source_term=source_term,
            outcome=MatchOutcome.SINGLE_OR_CONSISTENT,
            resolved_translation=project_text,
            resolved_source_ref="project_glossary+xiaotong_shared_glossary",
        )

    # 译法不一致 → conflicting_match，返回双候选及各自来源
    return QueryResult(
        source_term=source_term,
        outcome=MatchOutcome.CONFLICTING,
        conflicting_candidates=[
            GlossaryTranslation(text=project_text, source_ref="project_glossary", is_primary=True),
            GlossaryTranslation(text=shared_text, source_ref="xiaotong_shared_glossary", is_primary=True),
        ],
    )
