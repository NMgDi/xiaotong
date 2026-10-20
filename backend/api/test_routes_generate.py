"""
api/test_routes_generate.py

用 FastAPI TestClient 真实发 HTTP 请求，验证 请求 -> orchestrator -> 响应
这条完整链路的数据流转是否正确（mock 掉真实的 call_qwen，因为没有
DASHSCOPE_API_KEY，也不希望单元测试依赖真实网络调用）。

这一步跟 pipeline/test_orchestrator.py 的区别是：那边只测试 Python 函数
调用层面的 orchestrator 逻辑；这里测试的是"一个真实的 HTTP POST 请求
打进来，能不能得到一个格式正确的 JSON 响应"——包括 Pydantic 的请求校验、
响应体的字段名（camelCase alias）是否真的如预期序列化。
"""

from unittest.mock import patch
from fastapi.testclient import TestClient

from api.main import app
from generation.qwen_client import QwenResponse

client = TestClient(app)

# 2026-09-04 更新：routes_generate.py 的 _load_glossaries() 已从占位实现
# 换成真实查询 terminology/glossary_repository.py（数据库层），所以这里
# 的测试也要相应 mock 掉 repository 这一层——跟 mock call_qwen 是同样的
# 思路：这份测试关心的是"路由层的数据流转对不对"，不是"数据库查询本身
# 对不对"（数据库查询逻辑本身的验证见 terminology/test_glossary_repository.py，
# 那边用 sqlite 内存数据库模拟 PostgreSQL 做更贴近真实的集成测试）
def _mock_glossaries(project_glossary_id):
    """模拟 repository 层返回的术语库数据，形状对齐真实返回值"""
    from terminology.glossary_query import GlossaryEntry, GlossaryTranslation
    project_glossary = {
        "御赐金牌": GlossaryEntry(
            id="t1", source_term="御赐金牌", category="game_localization",
            status="confirmed",
            translations=[GlossaryTranslation(text="Imperial Golden Token", source_ref="project_glossary", is_primary=True)],
        ),
        "灭字堂": GlossaryEntry(
            id="t2", source_term="灭字堂", category="game_localization",
            status="confirmed",
            translations=[GlossaryTranslation(text="the 'Hall of Ending'", source_ref="project_glossary", is_primary=True)],
        ),
    }
    shared_glossary = {
        "灭字堂": GlossaryEntry(
            id="s1", source_term="灭字堂", category="game_localization",
            status="confirmed",
            translations=[GlossaryTranslation(text="the 'Reaper's Den'", source_ref="xiaotong_shared_glossary", is_primary=True)],
        ),
    }
    return project_glossary, shared_glossary


def test_health_check():
    resp = client.get("/health")
    assert resp.status_code == 200
    assert resp.json() == {"status": "ok"}
    print("[PASS] /health 健康检查正常")
    print()


def test_generate_single_match():
    """
    对照 pipeline/test_orchestrator.py 的场景1（御赐金牌，单一命中），
    但这里用真实 HTTP 请求验证，包括校验请求体格式、响应体字段名。
    """
    mock_response = QwenResponse(
        text="\"This token bears the Emperor's seal — before it, bow as you would before the throne.\"",
        model="qwen-max",
    )

    request_body = {
        "source_text": "御赐金牌，见此牌如见天子",
        "terms_to_check": ["御赐金牌"],
        "project_glossary_id": "yanyun-16",
        "weight_bands": {"cultural": "high", "readability": "mid"},
        "lang": "zh",
    }

    with patch("pipeline.orchestrator.call_qwen", return_value=mock_response), \
         patch("api.routes_generate.load_project_and_shared_glossaries", side_effect=_mock_glossaries):
        resp = client.post("/api/generate", json=request_body)

    assert resp.status_code == 200, f"期望200，实际 {resp.status_code}，响应体：{resp.text}"
    data = resp.json()

    # 验证响应体字段名是 camelCase（alias），不是 Python 的 snake_case，
    # 这是给前端消费的接口，字段名必须匹配前端 messageStore 的既有命名
    assert "translatedHtml" in data, f"响应体应包含 translatedHtml（camelCase），实际字段：{data.keys()}"
    assert "candidateState" in data
    assert data["candidateState"]["mode"] == "single"
    assert "Emperor's seal" in data["translated"]

    print("[PASS] POST /api/generate 单一命中场景，响应体字段名与前端一致（含真实术语库mock）")
    print(f"       响应: {data}")
    print()


def test_generate_conflict():
    """对照 pipeline/test_orchestrator.py 场景2（灭字堂冲突），验证冲突场景的完整响应结构"""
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

    request_body = {
        "source_text": "通灭山庄，江湖人称灭字堂",
        "terms_to_check": ["灭字堂"],
        "project_glossary_id": "yanyun-16",
        "weight_bands": {"cultural": "high", "readability": "mid"},
        "lang": "zh",
    }

    with patch("pipeline.orchestrator.call_qwen", return_value=mock_response), \
         patch("api.routes_generate.load_project_and_shared_glossaries", side_effect=_mock_glossaries):
        resp = client.post("/api/generate", json=request_body)

    assert resp.status_code == 200, f"期望200，实际 {resp.status_code}，响应体：{resp.text}"
    data = resp.json()

    assert data["candidateState"]["mode"] == "conflict"
    assert data["candidateState"]["conflictType"] == "terminology"
    slots = data["candidateState"]["conflictSlots"]
    assert len(slots) == 1
    assert slots[0]["slotId"] == "slot1"
    options = slots[0]["options"]
    assert len(options) == 2

    # 验证 default 逻辑：project_glossary 来源的候选应该被标记为 default=true
    project_option = next(o for o in options if o["sourceRef"] == "project_glossary")
    shared_option = next(o for o in options if o["sourceRef"] == "xiaotong_shared_glossary")
    assert project_option["default"] is True, "project_glossary来源应默认选中"
    assert shared_option["default"] is False

    print("[PASS] POST /api/generate 冲突场景，插槽结构+default选中逻辑正确")
    print(f"       响应: {data}")
    print()


def test_generate_invalid_request():
    """请求体缺少必填字段时，应该返回 422（Pydantic 校验失败），而不是 500"""
    resp = client.post("/api/generate", json={"source_text": ""})  # 缺少必填字段，且 source_text 为空
    assert resp.status_code == 422, f"期望422，实际 {resp.status_code}"
    print("[PASS] 请求体校验失败时正确返回 422")
    print()


def test_generate_model_failure_returns_502():
    """模型调用失败时，应该返回 502，而不是让异常直接冒出来变成裸露的 500"""
    from generation.qwen_client import QwenCallError

    request_body = {
        "source_text": "测试",
        "terms_to_check": [],
        "project_glossary_id": "test",
        "weight_bands": {"cultural": "mid", "readability": "mid"},
    }

    with patch("pipeline.orchestrator.call_qwen", side_effect=QwenCallError("模拟网络超时")), \
         patch("api.routes_generate.load_project_and_shared_glossaries", side_effect=_mock_glossaries):
        resp = client.post("/api/generate", json=request_body)

    assert resp.status_code == 502, f"期望502，实际 {resp.status_code}"
    print("[PASS] 模型调用失败时正确返回 502")
    print()


def test_generate_glossary_db_unavailable_returns_503():
    """
    新增场景：数据库不可用（比如 DATABASE_URL 未配置，或数据库连接失败）时，
    应该返回 503，而不是静默当作术语库为空继续跑下去——这是本轮从
    "占位空字典"改为"真实查数据库"之后新增的失败模式，必须单独测试，
    确认它被正确地当作错误处理，而不是被悄悄吞掉。
    """
    from terminology.glossary_repository import GlossaryRepositoryError

    request_body = {
        "source_text": "测试",
        "terms_to_check": ["某词"],
        "project_glossary_id": "test",
        "weight_bands": {"cultural": "mid", "readability": "mid"},
    }

    with patch(
        "api.routes_generate.load_project_and_shared_glossaries",
        side_effect=GlossaryRepositoryError("环境变量 DATABASE_URL 未设置"),
    ):
        resp = client.post("/api/generate", json=request_body)

    assert resp.status_code == 503, f"期望503，实际 {resp.status_code}"
    print("[PASS] 数据库不可用时正确返回 503（而不是静默当作术语库为空）")
    print()


def main():
    test_health_check()
    test_generate_single_match()
    test_generate_conflict()
    test_generate_invalid_request()
    test_generate_model_failure_returns_502()
    test_generate_glossary_db_unavailable_returns_503()
    print("=" * 40)
    print("全部测试跑完，请检查上方是否有 [FAIL] 或 AssertionError")


if __name__ == "__main__":
    main()
