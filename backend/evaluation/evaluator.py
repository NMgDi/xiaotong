"""
evaluation/evaluator.py

AI 评审：对一条"原文 + 译文"产出五维评分（0-100 或 null）与逐维详情文案。
对接前端 viewEval 的 runEvalReport() —— 前端把 messageStore[msgId].scores /
detail 的"无依据"占位替换为本模块的真实评审结果。

对照文档：小通 · 后端文件总览清单.docx → 评分引擎（AI评审）

职责边界：
- 只负责"调模型 → 解析 JSON → 校验形状"这一条链路，复用 qwen_client.py，
  不重复实现网络重试（那是 qwen_client 的职责），这里只做"内容格式"层面的
  重试（与 orchestrator._call_model_with_retry 同样的思路：模型输出 JSON
  跑偏时重新请求，最多 2 次）
- 不做术语库比对（official 维度的比对依据）——术语库当前为空，official
  是否可评由模型在 prompt 约束下自行判断：没有可比对的既定译法时输出 null，
  与前端"无依据"语义天然对齐，不编造分数
- 五个维度的定义与前端 dimLabels 保持同一套语义：
  cultural 文化保真 / readability 可读性 / community 社群契合 /
  official 官方一致 / risk 风险规避

输出形状（对齐前端 messageStore[msgId] 的消费方式）：
{
  "scores":  {"cultural": 60, ..., "risk": null},
  "detail": {
    "cultural": {"title": "...", "score": 60, "status": "一般",
                 "summary": "...", "highlights": "...", "issues": "...", "gap": "..."},
    ...
  }
}
detail 为单语言版本（由 lang 参数决定措辞语言），前端会把同一份内容
挂到 detail['zh-CN'] 与 detail['en'] 两处——这与 output_parser.py 的
"单语言输出、按需补齐"是同一个简化决策，当前版本不追求双语双份深度文案。

2026-09-15 缺陷修复（_parse_eval_json）：
此前的校验只检查"五维 key 是否齐全"（dim not in scores_raw），不检查
取值是否合理——当模型输出格式抖动（例如把分数误写成 true/false，或整个
scores 对象被输出成一套占位/异常值）时，只要五个 key 都"存在"，就会被
判定为合法结果直接放行，导致五维同时变成 None 却被当作"评审成功"返回
给前端，前端据此正常渲染出"全部无依据"，且不会报错、不会重试。
现在补一条合理性熔断：解析结束后如果五维分数全部为 None，视为模型
输出异常，纳入本模块已有的"内容格式重试"机制重新请求，而不是放行。
"""

import json
import logging
import re
from typing import Any, Optional

from generation.qwen_client import call_qwen, QwenCallError

logger = logging.getLogger("xiaotong.evaluator")

# 内容格式重试次数（不含首次尝试）——与 orchestrator.MAX_SLOT_PARSE_RETRIES 同思路：
# 模型输出 JSON 格式跑偏时原样重试；网络层重试在 qwen_client 内部已处理，两层互不混淆
MAX_EVAL_PARSE_RETRIES = 2

DIM_ORDER = ["cultural", "readability", "community", "official", "risk"]

_EVAL_SYSTEM_PROMPT_ZH = """你是一位资深的中文文化本地化译审，负责对译文做五维度评审。你必须只输出一个 JSON 对象，不要输出任何其他文字、注释或 Markdown 代码块标记。

五个评审维度（key 固定）：
- cultural   文化保真度：译文对原文文化专有元素（制度、称谓、意象、世界观概念）的保留与传达程度
- readability 可读性：目标读者的阅读流畅度、句法自然度、是否存在翻译腔
- community  社群契合度：译法与目标受众社群（如同题材作品的读者/玩家社群）已有惯用表达的距离
- official   官方术语一致性：与既定官方/项目术语库译法的一致性。若原文中没有任何可比对对的既定术语依据，该维度 score 输出 null，并在 summary 里如实说明"无比对依据"
- risk       风险规避度：是否引入政治、宗教、歧视等敏感或争议表述。若内容风险面过窄到无法形成有效判断，可以给出分数并说明置信度高，也可以输出 null 并说明理由；不许编造依据

输出 JSON 的精确形状（字段名必须完全一致）：
{
  "scores": {
    "cultural": 0到100的整数或null,
    "readability": 同上,
    "community": 同上,
    "official": 同上,
    "risk": 同上
  },
  "detail": {
    "cultural": {
      "title": "文化保真度",
      "score": 与scores.cultural相同的数字或null,
      "status": "两到四个字的等级词，如：优秀/良好/一般/偏弱/较低/无依据（score为null时必须是"无依据"）",
      "summary": "两三句话的总体评估，具体到译文里的实际词句，不写空话",
      "highlights": "做得好的具体位置与原因；没有就写空字符串",
      "issues": "存在问题的具体位置与原因；没有就写空字符串",
      "gap": "距离更高分数的具体缺口在哪里；score为null时说明补齐什么依据才能评分"
    },
    ...（readability / community / official / risk 四个维度同样结构，title 分别为：可读性 / 社群契合度 / 官方术语一致性 / 风险规避度）
  }
}

评分要求：
- 必须先逐句对照原文与译文再打分，summary/issues/highlights 里引用译文的具体词句作为证据
- score 为 null 的维度，status 必须是"无依据"，summary 必须解释为什么没有依据
- 不要给出 JSON 以外的任何内容"""

_EVAL_SYSTEM_PROMPT_EN = """You are a senior reviewer for Chinese-to-English cultural localization. You must output ONLY a single JSON object — no other text, no comments, no Markdown fences.

Five review dimensions (fixed keys):
- cultural    Cultural fidelity: how well culture-specific elements (institutions, titles, imagery, worldview concepts) are preserved and conveyed
- readability Readability: fluency and naturalness for the target reader; absence of translationese
- community   Community fit: distance from expressions already established in the target audience community (e.g. fans of similar works)
- official    Official terminology consistency: consistency with established official/project glossary renderings. If there is no established term to compare against, output null for this dimension's score and honestly state "no basis for comparison" in its summary
- risk        Risk avoidance: whether the translation introduces politically/religiously sensitive or objectionable content. If the risk surface is too narrow to judge meaningfully, you may give a score with a confidence note, or output null with a reason; never fabricate a basis

Exact JSON shape (field names must match exactly):
{
  "scores": {
    "cultural": integer 0-100 or null,
    "readability": ...,
    "community": ...,
    "official": ...,
    "risk": ...
  },
  "detail": {
    "cultural": {
      "title": "Cultural Fidelity",
      "score": same number or null as scores.cultural,
      "status": "a short grade word such as: Good/Fair/Weak/Low/No basis (must be exactly 'No basis' when score is null)",
      "summary": "2-3 sentences of overall assessment, citing actual words from the translation, no empty talk",
      "highlights": "specific good spots and why; empty string if none",
      "issues": "specific problems and why; empty string if none",
      "gap": "the concrete gap to a higher score; if score is null, state what basis would be needed"
    },
    ... (readability / community / official / risk share the same structure; titles: Readability / Community Fit / Official Terminology Consistency / Risk Avoidance)
  }
}

Scoring requirements:
- Compare source and translation sentence by sentence before scoring; cite concrete wording as evidence
- For any dimension with a null score, status must be "No basis" and the summary must explain why
- Output nothing other than the JSON object"""


class EvaluateError(Exception):
    """评估链路的统一失败异常（模型调用失败 / JSON 解析重试耗尽）"""


def run_evaluate(source_text: str, translated_text: str, lang: str = "zh") -> dict:
    """
    评估入口。抛出 EvaluateError。
    返回 {"scores": {...}, "detail": {...}}，形状见文件顶部说明。
    """
    system_prompt = _EVAL_SYSTEM_PROMPT_EN if lang == "en" else _EVAL_SYSTEM_PROMPT_ZH
    if lang == "en":
        user_prompt = (
            f"Source text:\n{source_text}\n\n"
            f"Translation to review:\n{translated_text}\n\n"
            "Review it now. Output only the JSON object."
        )
    else:
        user_prompt = (
            f"【原文】\n{source_text}\n\n"
            f"【待评审译文】\n{translated_text}\n\n"
            "请开始评审，只输出 JSON 对象。"
        )

    last_error: Optional[Exception] = None
    for attempt in range(1, MAX_EVAL_PARSE_RETRIES + 2):
        try:
            # 评估输出是一大段结构化 JSON，30 秒的默认超时不够，
            # 显式放宽到 120 秒；温度给低保证分数与文案稳定
            response = call_qwen(
                system_prompt, user_prompt,
                model="qwen-max", temperature=0.2, timeout_seconds=120,
            )
        except QwenCallError as e:
            raise EvaluateError(f"模型调用失败：{e}") from e

        try:
            return _parse_eval_json(response.text)
        except EvaluateError as e:
            last_error = e
            logger.warning("评估 JSON 解析失败（第 %d/%d 次尝试）：%s",
                           attempt, MAX_EVAL_PARSE_RETRIES + 1, e)

    raise EvaluateError(f"评估输出解析连续失败，最后一次错误：{last_error}")


def _parse_eval_json(raw_text: str) -> dict:
    """
    从模型输出里提取并校验评估 JSON。
    容错顺序：剥 Markdown 代码块 → 提取首个 { 到最后一个 } 之间的内容 →
    json.loads → 结构校验（五维齐全、score 类型合法、分数合理性）。
    """
    text = raw_text.strip()
    # 剥 ```json ... ``` 包裹（模型偶发不遵守"不要代码块标记"的指令）
    text = re.sub(r"^```(?:json)?\s*", "", text)
    text = re.sub(r"\s*```$", "", text).strip()

    start, end = text.find("{"), text.rfind("}")
    if start == -1 or end == -1 or end <= start:
        raise EvaluateError(f"输出中找不到 JSON 对象：{text[:200]}")

    try:
        data = json.loads(text[start:end + 1])
    except json.JSONDecodeError as e:
        raise EvaluateError(f"JSON 解析失败：{e}") from e

    if not isinstance(data, dict) or "scores" not in data or "detail" not in data:
        raise EvaluateError("JSON 缺少 scores 或 detail 字段")

    scores_raw = data["scores"]
    detail_raw = data["detail"]
    if not isinstance(scores_raw, dict) or not isinstance(detail_raw, dict):
        raise EvaluateError("scores 或 detail 不是对象")

    # ---- 校验并规范化 scores：五维齐全；值转为 int 或 None；越界裁剪 ----
    scores: dict[str, Optional[int]] = {}
    for dim in DIM_ORDER:
        val = _normalize_score(scores_raw.get(dim))
        if val is None and dim not in scores_raw:
            # 五维必须全部出现，缺维度视为格式跑偏 → 触发重试
            raise EvaluateError(f"scores 缺少维度 {dim}")
        scores[dim] = val

    # ---- 合理性熔断：五维同时为 None 视为模型输出异常，不当作合法结果放行 ----
    # 此前的逐维校验只检查"key 是否存在"，不检查"值是否合理"——模型把分数
    # 误写成 true/false，或整份 scores 对象被输出成一套占位/异常值时，五个
    # key 依然都"存在"，会被逐一放行，最终五维一起变成 None 却被当成评审
    # 成功返回。实际评审里，即便 official 常态无依据，其余四维几乎不会
    # 同时无依据；一旦五维全 None，判定为本次输出格式跑偏，交给上层
    # run_evaluate 的重试循环重新请求，而不是把这份异常结果当真返回。
    if all(v is None for v in scores.values()):
        raise EvaluateError("五维评分全部为 null，判定为模型输出格式异常")

    # ---- 校验并规范化 detail：五维齐全，字段补齐默认值 ----
    detail: dict[str, dict[str, Any]] = {}
    for dim in DIM_ORDER:
        d = detail_raw.get(dim)
        if not isinstance(d, dict):
            raise EvaluateError(f"detail 缺少维度 {dim}")
        detail[dim] = {
            "title": str(d.get("title") or dim),
            "score": _normalize_score(d.get("score")) if "score" in d else scores[dim],
            "status": str(d.get("status") or ("无依据" if scores[dim] is None else "")),
            "summary": str(d.get("summary") or ""),
            "highlights": str(d.get("highlights") or ""),
            "issues": str(d.get("issues") or ""),
            "gap": str(d.get("gap") or ""),
        }

    return {"scores": scores, "detail": detail}


def _normalize_score(val: Any) -> Optional[int]:
    """把模型输出的分数值规范化为 0-100 的 int 或 None；无法理解则视为 None"""
    if val is None:
        return None
    if isinstance(val, bool):
        return None
    if isinstance(val, (int, float)):
        num = int(round(val))
    elif isinstance(val, str):
        m = re.search(r"\d+", val)
        if not m:
            return None
        num = int(m.group())
    else:
        return None
    return max(0, min(100, num))
