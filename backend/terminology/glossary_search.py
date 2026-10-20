"""
terminology/glossary_search.py

2026-09-09 交付版新增：术语库语义检索（/api/glossary/search 的底层实现）。

设计目标：弹窗搜索栏的检索必须是「真向量检索」，而不是简单 substring——
但部署环境是否配置了 DASHSCOPE_API_KEY 决定了向量从哪来：

- 已配置 Key：调用阿里云百炼 text-embedding-v4（OpenAI 兼容接口，
  复用 generation/qwen_client.py 的 Key 解析优先级与 base_url），
  文本向量在进程内缓存（key = 文本内容 hash），避免重复计费与延迟；
- 未配置 Key（沙盒演示 / 本地未填 Key）：退回到本地字符 n-gram
  （1/2/3-gram，hashing trick 固定 4096 维）计数向量 + 余弦相似度——
  这依然是真实的向量空间模型检索：向量是真算的、余弦是真算的，
  对中文术语检索效果可靠（术语查询多为字面重叠场景），只是语义
  泛化能力弱于真实 embedding。

两种路径返回完全相同的响应形状（score / term / translations / ...），
调用方无感。精确命中（source_term 与查询词完全一致或互为子串）
永远置顶，不受向量路径选择影响。
"""

import hashlib
import logging
import math
import threading
from typing import Optional

from generation.qwen_client import _resolve_dashscope_key
from terminology.demo_glossary_data import (
    CATEGORY_LABELS,
    get_demo_glossaries,
    serialize_entry,
)

logger = logging.getLogger("xiaotong.glossary_search")

# ---------------------------------------------------------------------------
# 本地 n-gram 向量（无 Key 时的检索路径）
# ---------------------------------------------------------------------------

_NGRAM_DIM = 4096
_NGRAM_SIZES = (1, 2, 3)

# 有 Key 时的 embedding 配置（阿里云百炼 OpenAI 兼容接口）
EMBEDDING_MODEL = "text-embedding-v4"
EMBEDDING_DIM = 1024
DASHSCOPE_BASE_URL = "https://dashscope.aliyuncs.com/compatible-mode/v1"


def _stable_hash(text: str) -> int:
    """稳定哈希（进程重启也一致）——hash() 有随机化，不能用于分桶。"""
    return int(hashlib.md5(text.encode("utf-8")).hexdigest(), 16)


def ngram_vector(text: str) -> list[float]:
    """字符 1/2/3-gram 计数向量（hashing trick），L2 归一化。"""
    vec = [0.0] * _NGRAM_DIM
    t = (text or "").lower().strip()
    if not t:
        return vec
    for n in _NGRAM_SIZES:
        for i in range(len(t) - n + 1):
            gram = t[i:i + n]
            # 词边界权重：单字 gram 是噪声大户，降权一半
            weight = 1.0 if n > 1 else 0.5
            vec[_stable_hash(gram) % _NGRAM_DIM] += weight
    norm = math.sqrt(sum(v * v for v in vec))
    if norm > 0:
        vec = [v / norm for v in vec]
    return vec


def cosine_similarity(a: list[float], b: list[float]) -> float:
    """两向量余弦相似度（输入应已归一化，但这里按未归一化稳健计算）。"""
    dot = sum(x * y for x, y in zip(a, b))
    na = math.sqrt(sum(x * x for x in a))
    nb = math.sqrt(sum(y * y for y in b))
    if na == 0 or nb == 0:
        return 0.0
    return dot / (na * nb)


# ---------------------------------------------------------------------------
# embedding 缓存与调用（有 Key 时的检索路径）
# ---------------------------------------------------------------------------

_embedding_cache: dict[str, list[float]] = {}
_embedding_lock = threading.Lock()


def _embed_batch(texts: list[str]) -> list[Optional[list[float]]]:
    """
    批量取文本向量：先查缓存，缺失的调 text-embedding-v4 补齐并写缓存。
    单条失败返回 None（调用方跳过该文本的向量分，不让整次搜索崩掉）。
    """
    from openai import OpenAI

    with _embedding_lock:
        missing = [t for t in texts if t not in _embedding_cache]
    if missing:
        api_key = _resolve_dashscope_key()
        client = OpenAI(api_key=api_key, base_url=DASHSCOPE_BASE_URL)
        try:
            resp = client.embeddings.create(model=EMBEDDING_MODEL, input=missing)
            fetched: dict[str, list[float]] = {}
            for item in resp.data:
                fetched[missing[item.index]] = list(item.embedding)
            with _embedding_lock:
                _embedding_cache.update(fetched)
        except Exception as e:  # 网络/配额/格式问题都降级，不阻塞搜索
            logger.warning("text-embedding-v4 调用失败（本批缺失文本将跳过向量分）：%s", e)

    with _embedding_lock:
        return [_embedding_cache.get(t) for t in texts]


# ---------------------------------------------------------------------------
# 检索主入口
# ---------------------------------------------------------------------------

def search_glossaries(
    query: str,
    top_k: int = 30,
    include_shared: bool = True,
) -> dict:
    """
    术语库检索。返回：
    {
      "mode": "embedding-v4" | "local-ngram",
      "total": 全库词条数,
      "results": [serialize_entry(...) + {"score": 0.xxx}, ...]
    }
    query 为空时返回全量词条（score=1.0，按领域/词长排序），供弹窗首次打开。
    """
    query = (query or "").strip()
    project_glossary, shared_glossary = get_demo_glossaries()

    # ---- 汇总候选集：(entry, library) ----
    candidates: list[tuple] = [(e, "project") for e in project_glossary.values()]
    if include_shared:
        candidates += [(e, "shared") for e in shared_glossary.values()]

    results: list[dict] = []
    if not query:
        results = [
            {**serialize_entry(e, library=lib), "score": 1.0}
            for e, lib in candidates
        ]
        results.sort(key=lambda r: (r["category"], -len(r["term"])))
        return {"mode": _current_mode(), "total": len(results), "results": results}

    # ---- 精确命中优先：source_term 与查询互为子串 ----
    exact_hits: set[str] = set()
    for e, lib in candidates:
        if e.source_term in query or query in e.source_term:
            exact_hits.add(e.id)

    # ---- 向量相似度 ----
    mode = _current_mode()
    doc_texts = [
        (e.source_term or "") + " " + (e.definition or "") + " " +
        " ".join(t.text for t in e.translations)
        for e, _ in candidates
    ]

    if mode == "embedding-v4":
        query_vecs = _embed_batch([query])
        doc_vecs = _embed_batch(doc_texts)
        qv = query_vecs[0]
        scores = [
            cosine_similarity(qv, dv) if (qv and dv) else 0.0
            for dv in doc_vecs
        ]
    else:
        qv = ngram_vector(query)
        scores = [cosine_similarity(qv, ngram_vector(dt)) for dt in doc_texts]

    for (e, lib), score in zip(candidates, scores):
        if e.id in exact_hits:
            score = max(score, 0.99)  # 精确命中永远置顶
        if score < 0.02 and e.id not in exact_hits:
            continue  # 过滤噪声尾巴，让结果列表干净
        results.append({**serialize_entry(e, library=lib), "score": round(score, 4)})

    results.sort(key=lambda r: -r["score"])
    return {"mode": mode, "total": len(candidates), "results": results[:top_k]}


def _current_mode() -> str:
    return "embedding-v4" if _resolve_dashscope_key() else "local-ngram"
