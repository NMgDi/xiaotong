"""
terminology/test_glossary_query.py

手动跑一遍 glossary_query.py 的三种判定场景，不依赖 pytest，
直接 `python3 test_glossary_query.py` 跑，方便你以后改了代码随时验证没改坏。

覆盖场景对照 weight-mapping.json step_2_outcomes：
1. 单库命中（如"御赐金牌"只在项目库）
2. 两库命中且译法一致
3. 两库命中但译法冲突（如"灭字堂" —— 对应前端 msgDemoConflict 演示数据）
4. 两库都未命中
5. 边界情况：单库命中但该词条内部本身是 pending_decision（未裁决）
"""

from glossary_query import (
    GlossaryEntry,
    GlossaryTranslation,
    MatchOutcome,
    query_glossaries,
)


def make_entry(source_term, status, translations):
    """translations: list of (text, is_primary) tuples"""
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


def run_test(name, project_glossary, shared_glossary, term, expected_outcome):
    result = query_glossaries(term, project_glossary, shared_glossary)
    status = "PASS" if result.outcome == expected_outcome else "FAIL"
    print(f"[{status}] {name}")
    print(f"       outcome = {result.outcome.value}")
    if result.outcome == MatchOutcome.SINGLE_OR_CONSISTENT:
        print(f"       resolved = {result.resolved_translation!r} (from {result.resolved_source_ref})")
    elif result.outcome == MatchOutcome.CONFLICTING:
        for c in result.conflicting_candidates:
            print(f"       candidate = {c.text!r} (from {c.source_ref})")
    print()
    return status == "PASS"


def main():
    all_passed = True

    # ---- 场景1：单库命中（对照真实数据"御赐金牌"，只存在于项目库）----
    project = {"御赐金牌": make_entry("御赐金牌", "confirmed", [("Imperial Golden Token", True)])}
    shared = {}
    all_passed &= run_test(
        "场景1: 单库命中（御赐金牌，仅项目库）",
        project, shared, "御赐金牌",
        MatchOutcome.SINGLE_OR_CONSISTENT,
    )

    # ---- 场景2：两库命中且译法一致 ----
    project = {"陛下": make_entry("陛下", "confirmed", [("Your Majesty", True)])}
    shared = {"陛下": make_entry("陛下", "confirmed", [("Your Majesty", True)])}
    all_passed &= run_test(
        "场景2: 两库命中且译法一致（陛下）",
        project, shared, "陛下",
        MatchOutcome.SINGLE_OR_CONSISTENT,
    )

    # ---- 场景3：两库命中但译法冲突（对照前端演示数据"灭字堂"）----
    project = {"灭字堂": make_entry("灭字堂", "confirmed", [("the 'Hall of Ending'", True)])}
    shared = {"灭字堂": make_entry("灭字堂", "confirmed", [("the 'Reaper's Den'", True)])}
    all_passed &= run_test(
        "场景3: 两库命中但译法冲突（灭字堂，对照 msgDemoConflict）",
        project, shared, "灭字堂",
        MatchOutcome.CONFLICTING,
    )

    # ---- 场景4：两库都未命中（对照前端演示数据"江湖"）----
    project = {}
    shared = {}
    all_passed &= run_test(
        "场景4: 两库都未命中（江湖，对照 msgDemoTermDecision）",
        project, shared, "江湖",
        MatchOutcome.NO_MATCH,
    )

    # ---- 场景5：单库命中但词条内部本身未裁决 ----
    project = {
        "断肠散": make_entry(
            "断肠散", "pending_decision",
            [("Heartbreak Powder", False), ("Widow's Grief", False)],
        )
    }
    shared = {}
    all_passed &= run_test(
        "场景5: 单库命中但内部未裁决（pending_decision 边界情况）",
        project, shared, "断肠散",
        MatchOutcome.CONFLICTING,
    )

    print("=" * 40)
    print("全部通过" if all_passed else "存在失败用例，请检查")
    return 0 if all_passed else 1


if __name__ == "__main__":
    exit(main())
