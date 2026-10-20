"""
api/routes_eval_opt.py

评估（/api/evaluate）与优化（/api/optimize）两个入口。
对照文档：小通 · 后端文件总览清单.docx → 模块6 · routes_generate.py 的
职责范围描述（"生成/评估/优化三个入口"）——生成入口在 routes_generate.py，
评估与优化在本文件补齐，三入口至此全部真实可用。

职责边界与 routes_generate.py 一致：只做"HTTP请求 → 调用对应模块 →
转换成响应"的薄封装，业务逻辑在 evaluation/evaluator.py 与
evaluation/optimizer.py。
"""

import logging
from typing import Optional, Literal

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field, ConfigDict

from evaluation.evaluator import run_evaluate, EvaluateError
from evaluation.optimizer import run_optimize, OptimizeError, DimensionWeight

logger = logging.getLogger("xiaotong.api.eval_opt")

router = APIRouter(prefix="/api", tags=["evaluate-optimize"])


# ---------------------------------------------------------------------------
# 请求体
# ---------------------------------------------------------------------------

class EvaluateRequest(BaseModel):
    """
    POST /api/evaluate 的请求体，对照前端 runEvalReport() 读取的
    messageStore[msgId].original / .translated。
    """
    model_config = ConfigDict(str_strip_whitespace=True)

    source_text: str = Field(..., min_length=1, description="原文")
    translated_text: str = Field(..., min_length=1, description="待评审译文")
    lang: Literal["zh", "en"] = "zh"


class OptimizeWeightItem(BaseModel):
    """单个维度的调整值，对照前端 getCurrentWeights()[dim] 的 {value, band}"""
    value: int = Field(..., ge=0, le=100)
    band: Literal["low", "mid", "high"]


class OptimizeRequest(BaseModel):
    """
    POST /api/optimize 的请求体，对照前端 showOptimizeResult() 的输入：
    - source_text / current_translation 来自 messageStore[msgId]
    - weights 来自优化面板滑块的 getCurrentWeights()
    - conflict_strategy：冲突态消息进入优化前用哪个策略解开的（conservation /
      substitution），仅用于后端日志留痕，不参与生成逻辑——前端传进来的
      current_translation 已经是解开冲突后的确定文本
    """
    model_config = ConfigDict(str_strip_whitespace=True)

    source_text: str = Field(..., min_length=1, description="原文")
    current_translation: str = Field(..., min_length=1, description="当前译文（优化起点）")
    weights: dict[str, OptimizeWeightItem] = Field(default_factory=dict)
    temp_preference: Optional[str] = None
    conflict_strategy: Optional[Literal["conservation", "substitution"]] = None
    lang: Literal["zh", "en"] = "zh"


# ---------------------------------------------------------------------------
# 响应体
# ---------------------------------------------------------------------------

class EvaluateResponse(BaseModel):
    """
    形状直接对齐前端 messageStore[msgId] 的 scores / detail 字段——
    前端拿到后原样写回，渲染函数零改动。
    detail 为单语言版本（由请求 lang 决定），前端负责挂到
    detail['zh-CN'] 与 detail['en'] 两处。
    """
    scores: dict
    detail: dict


class OptimizeResponse(BaseModel):
    """对照前端 showOptimizeResult() 里的 resultText 与 changeNote"""
    optimized: str
    change_note: str = ""


# ---------------------------------------------------------------------------
# 路由
# ---------------------------------------------------------------------------

@router.post("/evaluate", response_model=EvaluateResponse)
def evaluate(request: EvaluateRequest) -> EvaluateResponse:
    """AI 五维评审入口，对接前端 runEvalReport()"""
    try:
        result = run_evaluate(
            source_text=request.source_text,
            translated_text=request.translated_text,
            lang=request.lang,
        )
    except EvaluateError as e:
        # 与 generate 一致：上游模型链路失败用 502，方便前端/运维区分问题性质
        logger.error("评估失败：%s", e)
        raise HTTPException(status_code=502, detail=str(e)) from e

    return EvaluateResponse(scores=result["scores"], detail=result["detail"])


@router.post("/optimize", response_model=OptimizeResponse)
def optimize(request: OptimizeRequest) -> OptimizeResponse:
    """按权重调整重新生成入口，对接前端 showOptimizeResult()"""
    weights = {
        dim: DimensionWeight(value=item.value, band=item.band)
        for dim, item in request.weights.items()
    }

    try:
        result = run_optimize(
            source_text=request.source_text,
            current_translation=request.current_translation,
            weights=weights,
            temp_preference=request.temp_preference,
            lang=request.lang,
        )
    except OptimizeError as e:
        logger.error("优化失败：%s", e)
        raise HTTPException(status_code=502, detail=str(e)) from e

    return OptimizeResponse(optimized=result["optimized"], change_note=result["change_note"])
