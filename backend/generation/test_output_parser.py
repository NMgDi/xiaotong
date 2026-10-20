"""
generation/test_output_parser.py

手动跑一遍 output_parser.py 的三类场景，`python3 test_output_parser.py` 直接跑。

覆盖场景：
1. 正常输出：一句话里有一个格式正确的冲突插槽（对照前端 msgDemoConflict）
2. 正常输出：完全没有插槽（大多数句子应该是这种情况——单一命中/未命中场景
   模型直接把词翻译进正文，不产出任何 <slot>）
3. 异常输出：插槽格式损坏（strategy 值非法），应该抛出 SlotParseError
4. 边界情况：候选文本本身包含撇号（真实场景很常见，比如 "Hall of Ending" 这类
   带撇号的英文译名），确认 HTML 转义正确、不会重复转义
"""

from output_parser import parse_model_output, SlotParseError


def test_normal_slot():
    """场景1：一句话中有一个格式正确的冲突插槽（撇号用普通单引号，贴近模型真实输出）"""
    raw = (
        "\"Tongmie Manor — known throughout the jianghu as "
        "<slot id=\"slot1\">"
        "<candidate strategy=\"conservation\" source=\"project_glossary\">"
        "<text>the 'Hall of Ending'</text>"
        "<rationale>保留灭字的字面构词所指，代价是堂的组织形制被简化为通用的Hall</rationale>"
        "</candidate>"
        "<candidate strategy=\"substitution\" source=\"xiaotong_shared_glossary\">"
        "<text>the 'Reaper's Den'</text>"
        "<rationale>用更易理解的Reaper意象替换，代价是灭字堂具体所指完全丢失</rationale>"
        "</candidate>"
        "</slot>.\""
    )

    result = parse_model_output(raw)

    assert len(result.slots) == 1, f"应解析出1个插槽，实际 {len(result.slots)}"
    slot = result.slots[0]
    assert slot.slot_id == "slot1"
    assert len(slot.candidates) == 2, f"应有2个候选，实际 {len(slot.candidates)}"

    conservation = next(c for c in slot.candidates if c.strategy == "conservation")
    substitution = next(c for c in slot.candidates if c.strategy == "substitution")
    assert conservation.text == "the 'Hall of Ending'", f"文本不匹配: {conservation.text!r}"
    assert substitution.text == "the 'Reaper's Den'", f"文本不匹配: {substitution.text!r}"
    assert conservation.source == "project_glossary"
    assert substitution.source == "xiaotong_shared_glossary"

    # plain_html 里插槽应该已经被替换成前端占位格式，且不应再包含 <candidate> 等原始标签
    assert "<slot" not in result.plain_html
    assert "<candidate" not in result.plain_html
    assert 'class="conflict-slot"' in result.plain_html
    assert 'data-slot-id="slot1"' in result.plain_html

    print("[PASS] 场景1：正常插槽解析 + plain_html 占位替换正确")
    print(f"       plain_html = {result.plain_html}")
    print()


def test_no_slot():
    """场景2：完全没有插槽的正常译文（单一命中场景）"""
    raw = "\"This token bears the Emperor's seal — before it, bow as you would before the throne.\""

    result = parse_model_output(raw)

    assert len(result.slots) == 0, "不应解析出任何插槽"
    assert result.plain_html == raw, "无插槽时 plain_html 应与原文完全一致"

    print("[PASS] 场景2：无插槽文本原样透传")
    print()


def test_invalid_strategy():
    """场景3：strategy 值不合法（用了旧标签"foreignizing"），应该抛出 SlotParseError"""
    raw = (
        "<slot id=\"slot1\">"
        "<candidate strategy=\"foreignizing\" source=\"project_glossary\">"
        "<text>某译文</text>"
        "<rationale>理由</rationale>"
        "</candidate>"
        "</slot>"
    )

    try:
        parse_model_output(raw)
        print("[FAIL] 场景3：应该抛出 SlotParseError 但没有抛出")
    except SlotParseError as e:
        print(f"[PASS] 场景3：正确捕获非法 strategy 值，错误信息：{e}")
    print()


def test_missing_candidate():
    """场景3b：slot 存在但一个 candidate 都解析不出来（比如模型漏写了 <text>）"""
    raw = (
        "<slot id=\"slot1\">"
        "<candidate strategy=\"conservation\" source=\"project_glossary\">"
        "<rationale>只有理由没有text</rationale>"
        "</candidate>"
        "</slot>"
    )

    try:
        parse_model_output(raw)
        print("[FAIL] 场景3b：应该抛出 SlotParseError 但没有抛出")
    except SlotParseError as e:
        print(f"[PASS] 场景3b：正确捕获缺失 <text> 的情况，错误信息：{e}")
    print()


def test_multiple_slots_one_broken():
    """
    场景4：一段文本里有两个插槽，一个正常一个损坏——
    确认损坏的那个不会导致正常的那个也解析失败，且错误信息里能同时看到问题，
    这是为了验证"一次性收集所有问题"的设计（见 output_parser.py 注释）
    """
    raw = (
        "<slot id=\"slot1\">"
        "<candidate strategy=\"conservation\" source=\"project_glossary\">"
        "<text>正常候选</text><rationale>理由</rationale>"
        "</candidate>"
        "<candidate strategy=\"substitution\" source=\"shared\">"
        "<text>另一个正常候选</text><rationale>理由</rationale>"
        "</candidate>"
        "</slot>"
        " 中间正文 "
        "<slot id=\"slot2\">"
        "<candidate strategy=\"domesticating\" source=\"project_glossary\">"  # 非法值
        "<text>坏候选</text><rationale>理由</rationale>"
        "</candidate>"
        "</slot>"
    )

    try:
        parse_model_output(raw)
        print("[FAIL] 场景4：应该抛出 SlotParseError 但没有抛出")
    except SlotParseError as e:
        # 应该只报 slot2 的问题，不应该连累 slot1
        assert "slot2" in str(e), "错误信息应该提到 slot2"
        assert "slot1" not in str(e), "不应该错误地把 slot1 也标记为有问题"
        print(f"[PASS] 场景4：多插槽场景下，只有损坏的插槽被报告，正常插槽不受影响")
        print(f"       错误信息：{e}")
    print()


def main():
    test_normal_slot()
    test_no_slot()
    test_invalid_strategy()
    test_missing_candidate()
    test_multiple_slots_one_broken()
    print("=" * 40)
    print("全部测试跑完，请检查上方是否有 [FAIL]")


if __name__ == "__main__":
    main()
