"""
api/schemas.py

请求/响应的数据校验模型，直接对照 messageStore 现有字段。
对照文档：小通 · 后端文件总览清单.docx → 模块6 · api/schemas.py（复杂度：低）

职责边界：
- 只定义 API 层的数据形状（用 Pydantic 做请求校验 + 响应序列化），
  不包含任何业务逻辑——业务逻辑在 pipeline/orchestrator.py 里
- 字段命名尽量贴近前端 xiaotong-v0_5_0.html 里 messageStore / candidateState /
  conflictSlots 的既有命名，减少前端接后端时的字段映射心智负担；
  但不强求 100% 一致（比如后端内部用 snake_case，前端 JS 习惯 camelCase，
  这层命名风格差异是正常的，接口层用 Pydantic 的 alias 处理，不强迫
  前端改代码风格，也不强迫后端 Python 代码违反 PEP8 用 camelCase）
"""

from typing import Optional, Literal
from pydantic import BaseModel, Field, ConfigDict


# ---------------------------------------------------------------------------
# 请求体
# ---------------------------------------------------------------------------

class WeightBandsRequest(BaseModel):
    """
    对照前端 getCurrentWeights() 的三档 band 值（"low"/"mid"/"high"），
    不是原始滑块数值——具体数值→档位的换算已经在前端完成
    （valueToBand()），后端不需要、也不应该重复这个换算逻辑，
    避免前后端各自维护一套边界判断（35/36、65/66）导致不一致。

    注意：这里只包含 prompt_builder.py 实际用到的两个维度
    （cultural 驱动术语层 fallback，readability 驱动句法层指令）。
    community / official / risk 三个维度目前不在生成请求里出现——
    它们驱动的是校验层（post_generation_check），本次生成请求不涉及，
    对照 weight-mapping.json pipeline 的 governs_dimensions 划分。
    """
    cultural: Literal["low", "mid", "high"]
    readability: Literal["low", "mid", "high"]


class StyleGuideRequest(BaseModel):
    """对照前端风格指南板块字段（sgToneRow / sgFormalityRow / sgAudienceText）"""
    tone: Optional[Literal["formal", "neutral", "casual"]] = None
    formality: Optional[Literal["low", "mid", "high"]] = None
    audience: Optional[str] = None


class GenerateRequest(BaseModel):
    """
    POST /api/generate 的请求体。

    terms_to_check：当前版本仍需调用方显式传入要检查的词表——这不是
    本次 API 层的疏漏，是 orchestrator.py 现有的明确限制（retrieval.py
    语义检索尚未实现，见 orchestrator.py 文件顶部说明）。真实场景下
    这份词表理论上应该由后端自动从原文中识别，但目前还做不到，
    暂时把这个负担转嫁给调用方（未来应该是前端的候选表机制或另一个
    识别接口来提供，不是要求译者手动列词——这里只是接口层面的临时妥协，
    不代表产品交互设计如此）。
    """
    model_config = ConfigDict(str_strip_whitespace=True)

    source_text: str = Field(..., min_length=1, description="待翻译原文")
    terms_to_check: list[str] = Field(
        default_factory=list,
        description="需要跑术语层判定的词列表（临时限制，见上方说明）",
    )
    project_glossary_id: str = Field(..., description="项目术语库标识，供后端查库用")
    weight_bands: WeightBandsRequest
    style_guide: Optional[StyleGuideRequest] = None
    temp_preference: Optional[str] = Field(
        default=None, description="临时偏好框自由文本，不做结构化解析"
    )
    lang: Literal["zh", "en"] = "zh"


# ---------------------------------------------------------------------------
# 响应体
# ---------------------------------------------------------------------------

class ConflictCandidateResponse(BaseModel):
    """
    对照前端 conflictSlots[].options[] 的单个候选。
    字段名直接对齐前端既有命名（sourceRef 而非 source，rationale 不分
    zh/en——当前版本只返回请求语言对应的单一 rationale，见
    output_parser.py ParsedCandidate 的说明；前端如果需要双语展示，
    需要另外发起对应语言的请求，或等待后续翻译服务补齐，这是当前版本
    明确的简化范围，不是本次 API 设计遗漏）。
    """
    id: str
    text: str
    strategy: Literal["conservation", "substitution"]
    source_ref: str = Field(alias="sourceRef")
    rationale: str
    default: bool = False

    model_config = ConfigDict(populate_by_name=True)


class ConflictSlotResponse(BaseModel):
    """对照前端 candidateState.conflictSlots[] 的单个插槽"""
    slot_id: str = Field(alias="slotId")
    options: list[ConflictCandidateResponse]

    model_config = ConfigDict(populate_by_name=True)


class CandidateStateResponse(BaseModel):
    """
    对照前端 messageStore[msgId].candidateState。
    mode 为 "single" 时 conflict_type / conflict_slots 均为空，
    前端按 mode 分支渲染（renderGenerateView 已有的逻辑），
    这里如实对齐，不额外发明新字段。
    """
    mode: Literal["single", "conflict"]
    conflict_type: Optional[Literal["terminology", "community"]] = Field(
        default=None, alias="conflictType"
    )
    conflict_slots: list[ConflictSlotResponse] = Field(
        default_factory=list, alias="conflictSlots"
    )

    model_config = ConfigDict(populate_by_name=True)


class GenerateResponse(BaseModel):
    """
    POST /api/generate 的响应体。
    字段形状对齐前端 messageStore[msgId] 需要的核心字段——
    但不是完整镜像：scores（五维度评分）、detail（评估详情）、
    pendingTermDecisions（疑似文化负载词决策）均不在这里，因为
    - scores/detail 属于评分引擎（AI评审）的产出，本次生成接口不涉及
    - pendingTermDecisions 是"两库都未命中、疑似文化负载词"场景的
      前端交互机制，目前 fallback 处理是直接让模型按三档指令翻译，
      还没有一条"识别出这是需要用户决策的新词"的判断逻辑接入进来，
      这是待办，不是本次响应体的遗漏
    """
    translated: str
    translated_html: str = Field(alias="translatedHtml")
    candidate_state: CandidateStateResponse = Field(alias="candidateState")

    model_config = ConfigDict(populate_by_name=True)


class ErrorResponse(BaseModel):
    """统一错误响应形状，供前端判断请求失败原因（网络/模型/格式解析等）"""
    error_type: Literal["model_call_failed", "slot_parse_failed", "invalid_request"]
    message: str
