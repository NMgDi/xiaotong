"""
pipeline/test_orchestrator.py

用 mock 替代真实的 qwen_client.call_qwen()，验证 orchestrator.py 整条链路的
"胶水逻辑"是否正确——不测试真实模型的生成质量（那需要真实 API Key 和网络），
只测试：术语层结果能否正确变成 prompt 的一部分、（手动构造的）模型输出能否
被正确解析、最终结果的形状是否符合 GenerateResult 的预期。

真正连上 DASHSCOPE_API_KEY 跑一次端到端的"真实"测试，建议等 API Key
配置好之后，在本地或部署环境单独跑一次 run_generate()，不适合放在
这种不依赖外部服务的单元测试里。
"""

from unittest.mock import patch

from orchestrator import (
    run_generate,
    OrchestratorInput,
    OrchestratorError,
)
from generation.prompt_builder import WeightBands, StyleGuide
from generation.qwen_client import QwenResponse
from terminology.glossary_query import GlossaryEntry, GlossaryTranslation


def make_entry(source_term, status, translations):
    return GlossaryEntry(
        id=f"test-{source_term}",
        source_term=source_term,
        category="game_localization",
        status=status,
        translations=[
            GlossaryTranslation(text=t, source_ref="test", is_primary=p)
            for t, p in translations
        ],
    )


def test_single_match_no_conflict():
    """
    场景1：全部词都是单一命中，模型应该直接产出正常译文（无插槽）。
    对照前端 msg2（御赐金牌）的场景——单一命中、mode: single。
    """
    project_glossary = {
        "御赐金牌": make_entry("御赐金牌", "confirmed", [("Imperial Golden Token", True)]),
    }
    shared_glossary = {}

    input_data = OrchestratorInput(
        source_text="御赐金牌，见此牌如见天子",
        terms_to_check=["御赐金牌"],
        project_glossary=project_glossary,
        shared_glossary=shared_glossary,
        weight_bands=WeightBands(cultural="high", readability="mid"),
        lang="zh",
    )

    # mock 模型直接按术语约束老实翻译，不产出任何插槽
    mock_response = QwenResponse(
        text="\"This token bears the Emperor's seal — before it, bow as you would before the throne.\"",
        model="qwen-max",
    )

    with patch("orchestrator.call_qwen", return_value=mock_response) as mock_call:
        result = run_generate(input_data)

        # 验证 prompt 里确实包含了术语约束
        called_system_prompt, called_user_prompt = mock_call.call_args[0]
        assert "御赐金牌" in called_user_prompt, "prompt 里应包含术语约束"
        assert "Imperial Golden Token" in called_user_prompt, "prompt 里应包含确定译法"

        assert result.has_conflict is False
        assert len(result.conflict_slots) == 0
        assert "Emperor's seal" in result.translated_plain

    print("[PASS] 场景1：单一命中，无冲突，prompt正确包含术语约束")
    print(f"       translated_plain = {result.translated_plain}")
    print()


def test_conflict_produces_slots():
    """
    场景2：术语冲突，模型应该产出插槽，orchestrator 应正确解析并标记 has_conflict。
    对照前端 msgDemoConflict（灭字堂）场景。
    """
    project_glossary = {
        "灭字堂": make_entry("灭字堂", "confirmed", [("the 'Hall of Ending'", True)]),
    }
    shared_glossary = {
        "灭字堂": make_entry("灭字堂", "confirmed", [("the 'Reaper's Den'", True)]),
    }

    input_data = OrchestratorInput(
        source_text="通灭山庄，江湖人称灭字堂",
        terms_to_check=["灭字堂"],
        project_glossary=project_glossary,
        shared_glossary=shared_glossary,
        weight_bands=WeightBands(cultural="high", readability="mid"),
        lang="zh",
    )

    mock_output_text = (
        "\"Tongmie Manor — known throughout the jianghu as "
        "<slot id=\"slot1\">"
        "<candidate strategy=\"conservation\" source=\"project_glossary\">"
        "<text>the 'Hall of Ending'</text>"
        "<rationale>保留灭字的字面所指</rationale>"
        "</candidate>"
        "<candidate strategy=\"substitution\" source=\"xiaotong_shared_glossary\">"
        "<text>the 'Reaper's Den'</text>"
        "<rationale>用更易理解的意象替换</rationale>"
        "</candidate>"
        "</slot>.\""
    )
    mock_response = QwenResponse(text=mock_output_text, model="qwen-max")

    with patch("orchestrator.call_qwen", return_value=mock_response):
        result = run_generate(input_data)

        assert result.has_conflict is True
        assert len(result.conflict_slots) == 1
        slot = result.conflict_slots[0]
        assert slot.slot_id == "slot1"
        assert len(slot.candidates) == 2
        assert 'data-slot-id="slot1"' in result.translated_html
        assert "<slot" not in result.translated_html, "translated_html不应残留原始<slot>标签"

    print("[PASS] 场景2：术语冲突正确产出插槽，has_conflict=True")
    print(f"       translated_html = {result.translated_html}")
    print()


def test_no_match_uses_fallback():
    """
    场景3：术语未命中，应该走 csi_fallback 生成指令并塞进 prompt，
    模型据此直接翻译（不产出插槽——未命中不等于冲突）。
    对照前端 msgDemoTermDecision（江湖）场景的术语层部分
    （注：真实的"疑似文化负载词待用户决策"UI交互是前端独立的
    pendingTermDecisions 机制，不是本模块的职责，这里只测术语层fallback本身）。
    """
    input_data = OrchestratorInput(
        source_text="此地虽非江湖，却也风波不断",
        terms_to_check=["江湖"],
        project_glossary={},
        shared_glossary={},
        weight_bands=WeightBands(cultural="high", readability="mid"),
        lang="zh",
    )

    mock_response = QwenResponse(
        text="\"This place may lie beyond the jianghu, yet it is far from free of storms.\"",
        model="qwen-max",
    )

    with patch("orchestrator.call_qwen", return_value=mock_response) as mock_call:
        result = run_generate(input_data)

        called_system_prompt, called_user_prompt = mock_call.call_args[0]
        # cultural=high 档应该用"尽量保留文化元素具体所指"这条指令
        assert "尽量保留文化元素具体所指" in called_user_prompt, \
            "未命中词应携带高档cultural的fallback指令"

        assert result.has_conflict is False

    print("[PASS] 场景3：未命中词正确携带cultural高档fallback指令")
    print()


def test_slot_parse_retry_exhausted():
    """
    场景4：模型持续输出格式错误的插槽，重试耗尽后应抛出 OrchestratorError，
    而不是让一个损坏的结果悄悄流到前端。
    """
    input_data = OrchestratorInput(
        source_text="测试文本",
        terms_to_check=[],
        project_glossary={},
        shared_glossary={},
    )

    # 每次调用都返回格式损坏的插槽（strategy用了已废弃的旧标签）
    broken_response = QwenResponse(
        text='<slot id="s1"><candidate strategy="foreignizing" source="x">'
             '<text>坏</text><rationale>坏</rationale></candidate></slot>',
        model="qwen-max",
    )

    with patch("orchestrator.call_qwen", return_value=broken_response) as mock_call:
        try:
            run_generate(input_data)
            print("[FAIL] 场景4：应该抛出 OrchestratorError 但没有抛出")
        except OrchestratorError as e:
            # MAX_SLOT_PARSE_RETRIES=2，应该总共尝试 3 次（首次+2次重试）
            assert mock_call.call_count == 3, f"应尝试3次，实际 {mock_call.call_count} 次"
            print(f"[PASS] 场景4：重试耗尽后正确抛出 OrchestratorError（共尝试 {mock_call.call_count} 次）")
    print()


def main():
    test_single_match_no_conflict()
    test_conflict_produces_slots()
    test_no_match_uses_fallback()
    test_slot_parse_retry_exhausted()
    print("=" * 40)
    print("全部测试跑完，请检查上方是否有 [FAIL]")


if __name__ == "__main__":
    main()
