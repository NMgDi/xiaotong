"""
api/routes_generate.py

对接前端「发送」动作：生成入口。
对照文档：小通 · 后端文件总览清单.docx → 模块6 · api/routes_generate.py（复杂度：低，因为前端形状已定）

职责边界：
- 只做「HTTP请求 → 调用 orchestrator → 转换成响应」这一层薄封装，
  不包含任何业务逻辑（业务逻辑都在 pipeline/orchestrator.py）
- 术语库数据（project_glossary / shared_glossary）的读取，通过
  terminology/glossary_repository.py 真实查询数据库——本文件不直接写
  SQL 或直接操作数据库连接，只调用 repository 层暴露的函数，这不是
  本路由文件的职责（2026-09-04 更新：此前是占位实现，现已接通真实
  数据库读取，见下方 _load_glossaries）
- 评估（/api/evaluate）与优化（/api/optimize）两个入口本次未实现——
  后端清单里 routes_generate.py 的职责范围是"生成/评估/优化三个入口"，
  但 orchestrator.py 目前只实现了"生成"这一条链路（校验层、评分引擎
  均未接入），本文件如实只暴露 generate 一个可用入口，不假装另外
  两个已经能用
"""

import logging
import re
from fastapi import APIRouter, HTTPException

from api.schemas import (
    GenerateRequest,
    GenerateResponse,
    CandidateStateResponse,
    ConflictSlotResponse,
    ConflictCandidateResponse,
)
from pipeline.orchestrator import (
    run_generate,
    OrchestratorInput,
    OrchestratorError,
)
from generation.prompt_builder import WeightBands, StyleGuide
from terminology.glossary_repository import (
    load_project_and_shared_glossaries,
    GlossaryRepositoryError,
)

logger = logging.getLogger("xiaotong.api.generate")

router = APIRouter(prefix="/api", tags=["generate"])


def _load_glossaries(project_glossary_id: str) -> tuple[dict, dict]:
    """
    从数据库真实查询项目术语库与小通通用库。
    薄封装 glossary_repository.load_project_and_shared_glossaries()，
    只做一件事：把数据库层的异常（GlossaryRepositoryError）转换成
    HTTP 层能理解的异常，不在这里掺入任何查询逻辑本身。
    """
    try:
        return load_project_and_shared_glossaries(project_glossary_id)
    except GlossaryRepositoryError as e:
        logger.error("术语库查询失败：%s", e)
        raise HTTPException(
            status_code=503,
            detail=f"术语库暂时不可用：{e}",
        ) from e


@router.post("/generate", response_model=GenerateResponse)
def generate(request: GenerateRequest) -> GenerateResponse:
    """
    生成入口，对照前端 handleSend()（勾选"需要小通生成译文"时的分支）。

    当前版本的已知限制（如实告知，不是本文件想隐藏的问题）：
    - 不做疑似文化负载词的 pendingTermDecisions 判断，未命中词一律
      直接按 fallback 三档指令交给模型处理

    2026-09-07 平台接入改动：
    - terms_to_check 为空时，自动从原文识别双库中已收录的术语
      （最长词优先的字典匹配），对齐 schemas.py 里写的"真实场景下这份
      词表应由后端自动从原文识别"的设计意图，调用方不再被迫传词表；
      显式传入 terms_to_check 的行为与原实现完全一致，不受影响
    """
    project_glossary, shared_glossary = _load_glossaries(request.project_glossary_id)

    terms_to_check = request.terms_to_check
    if not terms_to_check:
        terms_to_check = _auto_detect_terms(
            request.source_text, project_glossary, shared_glossary
        )
        if terms_to_check:
            logger.info("自动识别到术语：%s", terms_to_check)

    orchestrator_input = OrchestratorInput(
        source_text=request.source_text,
        terms_to_check=terms_to_check,
        project_glossary=project_glossary,
        shared_glossary=shared_glossary,
        weight_bands=WeightBands(
            cultural=request.weight_bands.cultural,
            readability=request.weight_bands.readability,
        ),
        style_guide=(
            StyleGuide(
                tone=request.style_guide.tone,
                formality=request.style_guide.formality,
                audience=request.style_guide.audience,
            )
            if request.style_guide
            else None
        ),
        temp_preference=request.temp_preference,
        lang=request.lang,
    )

    try:
        result = run_generate(orchestrator_input)
    except OrchestratorError as e:
        # 统一转换成 HTTP 502（上游服务——即模型调用/解析——失败），
        # 不用 500，因为这不是本服务自身代码报错，是依赖的外部模型
        # 调用链路失败，用更精确的状态码方便前端/运维区分问题性质
        logger.error("生成失败：%s", e)
        raise HTTPException(status_code=502, detail=str(e)) from e

    _normalize_slot_ids(result)
    _dedupe_slot_articles(result)

    return GenerateResponse(
        translated=result.translated_plain,
        translatedHtml=result.translated_html,
        candidateState=_build_candidate_state(result),
    )


_SLOT_ARTICLE_BEFORE_SLOT = re.compile(
    r'\b(the|a|an)\s+(<span class="conflict-slot"[^>]*>\s*(?:the|a|an)\b)',
    re.IGNORECASE,
)
_DUPLICATED_ARTICLE = re.compile(r'\b(the|a|an)\s+\1\b', re.IGNORECASE)


def _dedupe_slot_articles(result) -> None:
    """
    2026-09-09 交付版改动（新增函数）：冠词重复的机械去重。

    模型偶发在 slot 前多写一个冠词（"to the the 'Hall of Ending'"——slot 内
    候选译法自带 the）——这是桥接模型的输出毛刺，属于纯文本层面的机械重复，
    在 API 层做确定性去重：只删除"紧跟 slot 前面、且与 slot 内开头相同"的
    冠词，以及正文中相邻重复的冠词。不做任何语义改写，纯字符级修整。
    """
    if not getattr(result, "has_conflict", False):
        return

    new_html = _SLOT_ARTICLE_BEFORE_SLOT.sub(r"\2", result.translated_html or "")
    if new_html != result.translated_html:
        result.translated_html = new_html

    if result.translated_plain:
        result.translated_plain = _DUPLICATED_ARTICLE.sub(
            r"\1", result.translated_plain
        )


def _auto_detect_terms(
    source_text: str,
    project_glossary: dict,
    shared_glossary: dict,
) -> list[str]:
    """
    2026-09-07 平台接入改动（新增函数）：术语自动识别。

    最朴素可靠的字典匹配：把双库全部 source_term 按词长降序逐个在原文里找，
    命中的词从原文里遮蔽掉再找下一个，避免「短词是长词片段」时的重复命中。
    不涉及任何语义/向量检索（那是 retrieval.py 的职责），只是把调用方
    "手动列词"的负担收回到后端——检索升级后本函数内部实现可以整体替换，
    签名与返回值不变。
    """
    remaining_text = source_text
    detected: list[str] = []
    all_terms = set(project_glossary.keys()) | set(shared_glossary.keys())

    for term in sorted(all_terms, key=len, reverse=True):
        if term and term in remaining_text:
            detected.append(term)
            remaining_text = remaining_text.replace(term, "\u0000" * len(term))

    return detected


def _normalize_slot_ids(result) -> None:
    """
    2026-09-07 平台接入改动（新增函数）：插槽 ID 安全归一化。

    模型输出的 slot id 原样进入 translatedHtml 的 data-slot-id 属性，
    前端渲染时用 new RegExp(...) 对它做字面量替换——若 id 里出现正则
    特殊字符（引号/括号/反斜杠等），前端的 replace 会静默失配，插槽
    渲染不出来。这里在 API 层做一次纯机械的归一化：id 只保留
    [A-Za-z0-9_-]，不合法的统一改写成 SLOT_1/SLOT_2...，同时同步改写
    translatedHtml 里的占位 span，保证两处引用始终一致。
    """
    if not getattr(result, "has_conflict", False):
        return

    for index, slot in enumerate(result.conflict_slots, start=1):
        if re.fullmatch(r"[A-Za-z0-9_-]+", slot.slot_id or ""):
            continue

        safe_id = f"SLOT_{index}"
        old_attr = f'data-slot-id="{slot.slot_id}"'
        new_attr = f'data-slot-id="{safe_id}"'
        if old_attr in result.translated_html:
            result.translated_html = result.translated_html.replace(old_attr, new_attr)
        slot.slot_id = safe_id


def _build_candidate_state(result) -> CandidateStateResponse:
    """把 orchestrator.GenerateResult 转成响应体需要的 CandidateStateResponse"""
    if not result.has_conflict:
        return CandidateStateResponse(mode="single")

    conflict_slots = []
    for slot in result.conflict_slots:
        # 默认选中项目库来源的候选（对照前端 buildConflictSlotHtml() 注释里
        # "项目库优先，这是已经定案的排序规则"）；如果没有任何候选来自
        # project_glossary（理论上不该发生——两库冲突场景必然有一个候选来自
        # project_glossary，但防御性地处理一下），退而默认选第一个候选，
        # 不让 default 全部为 False（前端 buildConflictSlotHtml() 假定
        # 总有一个 default:true 的候选来决定初始渲染选中态，一个都不选中
        # 会导致前端插槽渲染逻辑出问题）。
        default_source = "project_glossary" if any(
            c.source == "project_glossary" for c in slot.candidates
        ) else (slot.candidates[0].source if slot.candidates else None)

        options = [
            ConflictCandidateResponse(
                id=candidate.id,
                text=candidate.text,
                strategy=candidate.strategy,
                sourceRef=candidate.source,
                rationale=candidate.rationale,
                default=(candidate.source == default_source),
            )
            for candidate in slot.candidates
        ]
        conflict_slots.append(
            ConflictSlotResponse(slotId=slot.slot_id, options=options)
        )

    return CandidateStateResponse(
        mode="conflict",
        conflictType="terminology",  # 当前 orchestrator 只处理术语层冲突，
                                       # community 冲突（校验层）尚未接入，
                                       # 这里如实固定为 terminology，不是遗漏
        conflictSlots=conflict_slots,
    )
