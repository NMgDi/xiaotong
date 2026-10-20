"""
api/routes_glossary.py

2026-09-09 交付版新增：术语库「演示可用子集」路由。

范围说明（诚实边界，与 main.py 挂载注释一致）：
- POST /api/glossary/search  术语检索（真向量：有 Key 走 text-embedding-v4，
  无 Key 走本地字符 n-gram 余弦，见 terminology/glossary_search.py）
- POST /api/glossary/add     新增词条真写入（写入演示术语库并持久化到
  terminology/user_added_terms.json；配置真实数据库后由 routes_glossary
  完整 CRUD 版本替换，本文件的响应形状保持兼容）
- POST /api/glossary/extract 「交给小通整理」：LLM 从粘贴的长文本里抽取
  术语候选（只给候选列表，不自动入库——确认写入走 /api/glossary/add）

术语的删除/编辑/状态流转仍属数据库版 CRUD 范围，本阶段不暴露。
"""

import json
import logging
import re
from typing import Optional

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, ConfigDict, Field

from terminology.glossary_search import search_glossaries
from terminology.demo_glossary_data import add_demo_term, CATEGORY_LABELS

logger = logging.getLogger("xiaotong.api.glossary")

router = APIRouter(prefix="/api/glossary", tags=["glossary"])


class GlossarySearchRequest(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=False)

    query: str = ""
    top_k: int = Field(default=30, ge=1, le=100)


class GlossaryAddRequest(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)

    term: str = Field(..., min_length=1, max_length=60, description="中文术语")
    translation: str = Field(..., min_length=1, max_length=200, description="确定译法（英文）")
    definition: str = Field(default="", max_length=500, description="释义")
    category: str = Field(default="game_localization", description="六大领域 key")
    target_library: str = Field(default="project", pattern="^(project|shared)$")


class GlossaryExtractRequest(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=False)

    text: str = Field(..., min_length=2, max_length=20000, description="待抽取的原始长文本")
    max_terms: int = Field(default=12, ge=1, le=30)


# ---------------------------------------------------------------------------
# 检索
# ---------------------------------------------------------------------------

@router.post("/search")
def glossary_search(request: GlossarySearchRequest) -> dict:
    """术语检索：空 query 返回全量词条（弹窗首开），有关键词走向量检索。"""
    try:
        return search_glossaries(request.query, top_k=request.top_k)
    except Exception as e:  # 检索层异常不让弹窗白屏，转成可读的 500
        logger.error("术语检索失败：%s", e)
        raise HTTPException(status_code=500, detail=f"术语检索失败：{e}") from e


# ---------------------------------------------------------------------------
# 新增（真写入）
# ---------------------------------------------------------------------------

@router.post("/add")
def glossary_add(request: GlossaryAddRequest) -> dict:
    """新增词条真写入：进入演示术语库并持久化，下一次生成/检索立即生效。"""
    if request.category not in CATEGORY_LABELS:
        raise HTTPException(
            status_code=400,
            detail=f"未知的领域分类：{request.category}（可用：{ '、'.join(CATEGORY_LABELS) }）",
        )
    try:
        entry = add_demo_term(
            source_term=request.term,
            translation_text=request.translation,
            definition=request.definition,
            category=request.category,
            target_library=request.target_library,
        )
    except Exception as e:
        logger.error("术语写入失败：%s", e)
        raise HTTPException(status_code=500, detail=f"术语写入失败：{e}") from e

    return {"ok": True, "entry": entry, "message": f"词条「{request.term}」已写入术语库"}


# ---------------------------------------------------------------------------
# 交给小通整理（LLM 抽词，只出候选不自动入库）
# ---------------------------------------------------------------------------

_EXTRACT_SYSTEM_PROMPT = """你是术语库整理助手。用户会给你一段中文长文本，请从中找出值得收录进"文化本地化术语库"的术语候选——文化负载词、专有名词、制度/风俗/世界观概念词优先，普通动词、形容词、通用词不要。
你必须只输出一个 JSON 对象，不输出任何其他文字或代码块标记。形状：
{"candidates": [{"term": "中文术语", "suggested_translation": "建议英文译法", "definition": "一句话中文释义", "category": "六大领域之一"}]}
六大领域 category 只能取：game_localization（游戏）、literary_subtitle（文学/影视字幕）、brand_commercial（品牌/商业）、news_media（新闻/外宣）、corporate_docs（企业/产品文档）、ethnic_culture_outreach（民族文化外宣）。
最多给出 max_terms 条，按重要性排序。若无值得收录的词，输出 {"candidates": []}。"""


@router.post("/extract")
def glossary_extract(request: GlossaryExtractRequest) -> dict:
    """交给小通整理：LLM 抽取术语候选。候选经用户确认后由 /add 真写入。"""
    from generation.qwen_client import call_qwen, QwenCallError

    user_prompt = (
        f"max_terms = {request.max_terms}\n"
        f"【长文本】\n{request.text}\n\n"
        "请开始抽取，只输出 JSON 对象。"
    )
    try:
        response = call_qwen(
            _EXTRACT_SYSTEM_PROMPT, user_prompt,
            model="qwen-max", temperature=0.1, timeout_seconds=120,
        )
    except QwenCallError as e:
        logger.error("术语抽取模型调用失败：%s", e)
        raise HTTPException(status_code=502, detail=f"模型调用失败：{e}") from e

    # ---- 解析 JSON（剥代码块 → 提取首尾大括号 → 校验形状）----
    text = response.text.strip()
    text = re.sub(r"^```(?:json)?\s*", "", text)
    text = re.sub(r"\s*```$", "", text).strip()
    start, end = text.find("{"), text.rfind("}")
    if start == -1 or end <= start:
        raise HTTPException(status_code=502, detail=f"抽取结果不是合法 JSON：{text[:120]}")
    try:
        data = json.loads(text[start:end + 1])
    except json.JSONDecodeError as e:
        raise HTTPException(status_code=502, detail=f"抽取结果 JSON 解析失败：{e}") from e

    candidates = []
    for c in data.get("candidates", [])[:request.max_terms]:
        if not isinstance(c, dict):
            continue
        term = str(c.get("term") or "").strip()
        if not term:
            continue
        candidates.append({
            "term": term,
            "suggested_translation": str(c.get("suggested_translation") or "").strip(),
            "definition": str(c.get("definition") or "").strip(),
            "category": c.get("category") if c.get("category") in CATEGORY_LABELS else "game_localization",
        })

    return {"ok": True, "candidates": candidates}
