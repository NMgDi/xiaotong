"""
generation/qwen_client.py

封装阿里云百炼 Qwen-Max / Qwen-Plus 调用，含重试与超时处理
对照文档：小通 · 后端文件总览清单.docx → 模块3 · qwen_client.py（复杂度：低）

职责边界：
- 只负责"把一段 prompt 发出去、拿到文本回来"这件事本身，以及网络层面的
  重试/超时——不理解 prompt 的内容结构，不解析插槽 XML（那是 output_parser.py
  的职责），不决定用哪个模型或者怎么组装 prompt（那是 prompt_builder.py /
  orchestrator.py 的职责）。这个边界划分是刻意的：qwen_client.py 应该是
  一个可以脱离"小通"这个产品语境、单独复用的通用调用封装。

模型选择说明（阿里云百炼 · OpenAI 兼容接口）：
- qwen-max：默认用于正式生成（术语层+句法层合并调用、risk 高档软化建议等
  需要较强推理与格式遵循能力的场景）
- qwen-plus：可选用于成本敏感、格式简单的轻量判断（如 risk 中档的是非题），
  但本模块不强制区分，调用方通过 model 参数自行选择，qwen_client.py 只是
  透传，不内置"什么场景该用哪个模型"的业务判断。

环境变量：
    DASHSCOPE_API_KEY  —— 阿里云百炼 API Key，从环境变量读取，不硬编码，
                           也不作为函数参数传入（避免 API Key 意外被日志打印
                           或传递到不该到达的地方）。
"""

import os
import json
import time
import logging
import urllib.request
import urllib.error
from dataclasses import dataclass
from typing import Optional

from openai import OpenAI, APITimeoutError, APIConnectionError, RateLimitError

# ---------------------------------------------------------------------------
# 2026-09-09 交付版改动：API Key 解析优先级（环境变量 > qwen_client_key.py > GLM 桥接）
# ---------------------------------------------------------------------------
# 1) 环境变量 DASHSCOPE_API_KEY（部署环境推荐方式，密钥不落盘）；
# 2) generation/qwen_client_key.py 的 DASHSCOPE_API_KEY（本地单机使用者把 Key
#    填进那个文件即可，该文件已列入 .gitignore，不会被提交或打包泄露）；
# 3) 两者都未配置时，call_qwen 自动切换到本地 GLM 桥接（见下方桥接分支），
#    整条生成链路无需任何 Key 即可跑通。
# 注意：绝不在此处 setdefault 一个占位 Key（如 "sk-"）——那会让上层误判
# "已配置"而走 Qwen 路径，把桥接兜底彻底锁死（曾踩过的坑，不要改回去）。


def _resolve_dashscope_key() -> str:
    """按优先级解析可用的 DASHSCOPE API Key，返回空字符串表示未配置。"""
    env_key = (os.environ.get("DASHSCOPE_API_KEY") or "").strip()
    if env_key:
        return env_key

    try:
        # 本地填 Key 文件：由 qwen_client_key.py 模板复制而来，无第三方依赖
        from generation.qwen_client_key import DASHSCOPE_API_KEY as file_key  # type: ignore
        file_key = (file_key or "").strip()
        # 模板占位值（以【开头，或恰好等于空模板）一律视为未填写
        if file_key and not file_key.startswith("\u3010"):
            return file_key
    except ImportError:
        pass

    return ""

# ---------------------------------------------------------------------------
# 2026-09-07 平台接入改动：GLM 桥接（新增，不改变原有 Qwen 路径）
# ---------------------------------------------------------------------------
# 部署环境未配置 DASHSCOPE_API_KEY 时（如云端沙箱预览），调用链自动切换到
# 本地 GLM 桥接（Next.js /api/llm/bridge，由 z-ai-web-dev-sdk 驱动），
# 让整条「术语层 → prompt组装 → 模型调用 → 插槽解析」链路无需任何 API Key
# 即可跑通。一旦配置了 DASHSCOPE_API_KEY，下面的 Qwen 路径优先生效，
# 桥接自动退场——两个路径产出的都是同一个 QwenResponse 形状，
# orchestrator / output_parser 完全无感。
GLM_BRIDGE_URL = os.environ.get(
    "GLM_BRIDGE_URL", "http://127.0.0.1:3000/api/llm/bridge"
)
GLM_BRIDGE_TIMEOUT_SECONDS = 180  # 生成类请求可能较长，比 Qwen 默认 30s 放宽

logger = logging.getLogger("xiaotong.qwen_client")

# 阿里云百炼提供 OpenAI 兼容接口，直接用 openai SDK 打过去，
# 不需要单独装阿里云自己的 SDK——减少一个依赖
DASHSCOPE_BASE_URL = "https://dashscope.aliyuncs.com/compatible-mode/v1"

DEFAULT_MODEL = "qwen-max"
DEFAULT_TIMEOUT_SECONDS = 30
DEFAULT_MAX_RETRIES = 3
# 重试之间的等待时间按次数递增（1s, 2s, 4s...），避免密集重试时
# 对下游造成瞬时压力，也给限流恢复留出时间
RETRY_BACKOFF_BASE_SECONDS = 1


class QwenCallError(Exception):
    """
    统一的调用失败异常，包装底层 openai SDK 抛出的各种异常类型，
    让 orchestrator.py 只需要 catch 这一种异常，不需要认识
    APITimeoutError / APIConnectionError / RateLimitError 等一堆底层类型。
    """
    def __init__(self, message: str, retries_exhausted: bool = False):
        super().__init__(message)
        self.retries_exhausted = retries_exhausted


@dataclass
class QwenResponse:
    """
    调用结果的统一形状。text 是模型返回的原始文本（可能包含
    prompt_builder.py 要求模型输出的 <slot> XML 标记，此处不做任何解析，
    原样返回——解析是 output_parser.py 的职责）。
    """
    text: str
    model: str
    finish_reason: Optional[str] = None
    # 供 orchestrator.py 记录日志/调试用，非必需字段
    usage_prompt_tokens: Optional[int] = None
    usage_completion_tokens: Optional[int] = None


def _get_client() -> OpenAI:
    api_key = _resolve_dashscope_key()
    if not api_key:
        raise QwenCallError(
            "DASHSCOPE_API_KEY 未配置——请设置环境变量，或在 "
            "generation/qwen_client_key.py 中填入你的阿里云百炼 API Key。"
        )
    return OpenAI(api_key=api_key, base_url=DASHSCOPE_BASE_URL)


def call_qwen(
    system_prompt: str,
    user_prompt: str,
    model: str = DEFAULT_MODEL,
    temperature: float = 0.3,
    timeout_seconds: int = DEFAULT_TIMEOUT_SECONDS,
    max_retries: int = DEFAULT_MAX_RETRIES,
) -> QwenResponse:
    """
    2026-09-07 平台接入改动：函数入口增加一条分支——未配置 DASHSCOPE_API_KEY
    时走本地 GLM 桥接，其余行为与原实现完全一致。
    """
    if not _resolve_dashscope_key():
        logger.info(
            "未配置 DASHSCOPE_API_KEY，自动切换到本地 GLM 桥接（%s）",
            GLM_BRIDGE_URL,
        )
        return _call_via_glm_bridge(
            system_prompt, user_prompt, temperature=temperature, max_retries=max_retries
        )

    """
    调用 Qwen 模型，失败时按指数退避自动重试。

    参数：
        system_prompt:  系统提示词（人设/规则），由 prompt_builder.py 组装好传入，
                         本函数不理解其内容
        user_prompt:     用户消息内容，同上由 prompt_builder.py 组装
        model:           模型名，默认 qwen-max
        temperature:     采样温度。默认给了偏低的 0.3——因为小通的场景是
                         "遵循术语库+风格指南生成"，不是自由创作，需要输出
                         相对稳定可控（尤其是插槽 XML 格式要求模型严格遵守
                         格式，温度太高容易输出格式跑偏）；如果调用方判断
                         某个场景需要更高创造性，可自行传参覆盖，本函数不
                         替调用方做场景判断。
        timeout_seconds: 单次请求超时时间
        max_retries:     最大重试次数（含首次尝试）。仅对网络层面的临时性
                         错误（超时/连接失败/限流）重试；模型返回的内容
                         本身有问题（如格式不对）不属于本函数的重试范围，
                         那是 output_parser.py 解析失败后，由 orchestrator.py
                         决定要不要用不同 prompt 重新生成一次，跟这里的
                         网络重试是两回事，不要混在一起。

    返回：QwenResponse

    抛出：QwenCallError（重试耗尽后仍失败，或 API Key 未配置）
    """
    client = _get_client()

    last_error: Optional[Exception] = None
    for attempt in range(1, max_retries + 1):
        try:
            response = client.chat.completions.create(
                model=model,
                messages=[
                    {"role": "system", "content": system_prompt},
                    {"role": "user", "content": user_prompt},
                ],
                temperature=temperature,
                timeout=timeout_seconds,
            )
            choice = response.choices[0]
            return QwenResponse(
                text=choice.message.content or "",
                model=model,
                finish_reason=choice.finish_reason,
                usage_prompt_tokens=getattr(response.usage, "prompt_tokens", None),
                usage_completion_tokens=getattr(response.usage, "completion_tokens", None),
            )

        except (APITimeoutError, APIConnectionError, RateLimitError) as e:
            last_error = e
            logger.warning(
                "Qwen 调用失败（第 %d/%d 次尝试）：%s: %s",
                attempt, max_retries, type(e).__name__, e,
            )
            if attempt < max_retries:
                wait_seconds = RETRY_BACKOFF_BASE_SECONDS * (2 ** (attempt - 1))
                time.sleep(wait_seconds)
            # 循环结束后若仍失败，走到下面的统一抛出逻辑

        except Exception as e:
            # 非网络层面的异常（如认证失败、请求参数不合法）不重试，
            # 重试也不会成功，直接快速失败比等三次重试更节省时间、
            # 也能更快让调用方发现是配置问题而非临时网络抖动
            logger.error("Qwen 调用遇到不可重试的错误：%s: %s", type(e).__name__, e)
            raise QwenCallError(f"Qwen 调用失败（不可重试）：{e}") from e

    raise QwenCallError(
        f"Qwen 调用重试 {max_retries} 次后仍失败，最后一次错误：{last_error}",
        retries_exhausted=True,
    )


def _call_via_glm_bridge(
    system_prompt: str,
    user_prompt: str,
    temperature: float = 0.3,
    max_retries: int = DEFAULT_MAX_RETRIES,
) -> QwenResponse:
    """
    2026-09-07 平台接入改动（新增函数）：通过本地 GLM 桥接完成一次模型调用。

    - 只负责把 prompt 发出去、拿到文本回来，与 call_qwen 同一职责边界，
      不理解 prompt 内容、不解析插槽 XML
    - 仅对网络层面的临时性错误（超时/连接失败/网关 5xx）按指数退避重试，
      与 call_qwen 的重试策略保持同一原则
    - 返回值与 call_qwen 完全同形状（QwenResponse），model 字段如实标注
      来源为 "glm-bridge"，方便日志区分当次生成走的是哪条路径
    """
    payload = json.dumps(
        {
            "system": system_prompt,
            "user": user_prompt,
            "temperature": temperature,
        }
    ).encode("utf-8")

    last_error: Optional[Exception] = None
    for attempt in range(1, max_retries + 1):
        try:
            req = urllib.request.Request(
                GLM_BRIDGE_URL,
                data=payload,
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with urllib.request.urlopen(
                req, timeout=GLM_BRIDGE_TIMEOUT_SECONDS
            ) as resp:
                body = json.loads(resp.read().decode("utf-8"))

            text = body.get("text") or ""
            if not text.strip():
                raise ValueError("GLM 桥接返回了空文本")
            return QwenResponse(
                text=text,
                model=f"glm-bridge({body.get('model', 'unknown')})",
                finish_reason=body.get("finish_reason"),
            )

        except urllib.error.HTTPError as e:
            # 桥接层把上游错误包成 502 返回；4xx 属于请求本身问题（如空 prompt），
            # 重试也不会成功，直接快速失败——与 call_qwen 对不可重试错误的处理一致
            last_error = e
            logger.warning(
                "GLM 桥接调用失败（第 %d/%d 次尝试），HTTP %s：%s",
                attempt, max_retries, e.code, e.read().decode("utf-8", "ignore")[:300],
            )
            if e.code < 500:
                break
            if attempt < max_retries:
                time.sleep(RETRY_BACKOFF_BASE_SECONDS * (2 ** (attempt - 1)))

        except (urllib.error.URLError, TimeoutError, json.JSONDecodeError, ValueError) as e:
            last_error = e
            logger.warning(
                "GLM 桥接调用失败（第 %d/%d 次尝试）：%s: %s",
                attempt, max_retries, type(e).__name__, e,
            )
            if attempt < max_retries:
                time.sleep(RETRY_BACKOFF_BASE_SECONDS * (2 ** (attempt - 1)))

    raise QwenCallError(
        f"GLM 桥接调用重试 {max_retries} 次后仍失败，最后一次错误：{last_error}。"
        f"若这是正式部署环境，请配置 DASHSCOPE_API_KEY 走 Qwen 路径；"
        f"若在沙箱预览环境，请确认 Next.js 服务（{GLM_BRIDGE_URL}）正在运行。",
        retries_exhausted=True,
    )
