"""
terminology/demo_glossary_data.py

2026-09-09 交付版扩充（在 2026-09-07 平台接入版基础上扩写）：

本模块是「无数据库演示模式」的数据源。当部署环境未配置 DATABASE_URL 时，
glossary_repository.load_project_and_shared_glossaries() 会退回到本模块
提供的内存演示术语库，而不是直接抛错——这样平台在"尚未部署 PostgreSQL"
的环境（如云端沙箱预览、本地 Windows 无数据库的快速体验）也能完整跑通
生成链路，包括单一命中、双库冲突插槽、未命中 fallback 三种术语场景。

数据构成：
- 内置词条 30 条：前 3 条 100% 来自 db/seed_test_data.sql（燕云十六声项目：
  御赐金牌单一命中 / 灭字堂项目库·通用库双译法冲突），其余 27 条按小通
  六大本地化领域（game_localization / literary_subtitle / brand_commercial /
  news_media / corporate_docs / ethnic_culture_outreach）扩写，覆盖武侠游戏
  与文化出海高频词。
- 用户新增词条：运行期通过 POST /api/glossary/add 写入，持久化到本目录
  user_added_terms.json（JSON 文件存储，无数据库环境的轻量持久化方案）。
  配置了 DATABASE_URL 之后本模块整体退场，一切以真实数据库为准。

字段形状与 glossary_query.py 的 GlossaryEntry / GlossaryTranslation 完全
一致，与真实数据库读出来的结果可互换。
"""

import json
import logging
import threading
import uuid
from pathlib import Path

from terminology.glossary_query import GlossaryEntry, GlossaryTranslation

logger = logging.getLogger("xiaotong.demo_glossary")

# 对照 seed_test_data.sql 里 INSERT 的项目 ID（燕云十六声）
DEMO_PROJECT_ID = "11111111-1111-1111-1111-111111111111"

# 六大本地化领域（对照 db/schema.sql categories 表，供搜索接口回填领域标签）
CATEGORY_LABELS = {
    "game_localization": "游戏本地化",
    "literary_subtitle": "文学 / 影视字幕",
    "brand_commercial": "品牌 / 商业文案出海",
    "news_media": "新闻媒体 / 外宣文稿",
    "corporate_docs": "企业官网 / 产品文档出海",
    "ethnic_culture_outreach": "民族文化外宣",
}

# 用户新增词条的持久化文件（与本模块同目录）
_USER_STORE_PATH = Path(__file__).resolve().parent / "user_added_terms.json"
_USER_STORE_LOCK = threading.Lock()


def _entry(
    id: str,
    source_term: str,
    category: str,
    definition: str,
    translations: list[tuple[str, str]],
    status: str = "confirmed",
) -> GlossaryEntry:
    """内置词条的快捷构造器：translations 是 (text, source_ref) 元组列表。"""
    return GlossaryEntry(
        id=id,
        source_term=source_term,
        category=category,
        status=status,
        translations=[
            GlossaryTranslation(text=text, source_ref=source_ref, is_primary=(i == 0))
            for i, (text, source_ref) in enumerate(translations)
        ],
        definition=definition,
    )


# ---------------------------------------------------------------------------
# 内置项目库词条（燕云十六声 + 武侠游戏向扩充）
# ---------------------------------------------------------------------------

def _builtin_project_entries() -> list[GlossaryEntry]:
    return [
        # -- 御赐金牌：仅项目库命中，单一确定译法（对照 seed 第一条）--
        _entry(
            "22222222-2222-2222-2222-222222222221",
            "御赐金牌", "game_localization",
            "皇权在江湖中的具象延伸，持牌者所到之处享见驾之礼",
            [("Imperial Golden Token", "project_glossary")],
        ),
        # -- 灭字堂：项目库译法（与通用库构成真实冲突，对照 seed 第二条）--
        _entry(
            "22222222-2222-2222-2222-222222222222",
            "灭字堂", "game_localization",
            "通灭山庄旗下的执行机构",
            [("the 'Hall of Ending'", "project_glossary")],
        ),
        _entry(
            "demo-p-003",
            "沿途州府", "game_localization",
            "古代沿驿道设置的州县地方官府，持牌者通行时须以礼相待的行政节点",
            [("the prefectures along his route", "project_glossary")],
        ),
        _entry(
            "demo-p-004",
            "轻功", "game_localization",
            "武侠虚构武功，身法迅捷如燕、可凌空数丈的轻身功夫",
            [("qinggong", "project_glossary")],
        ),
        _entry(
            "demo-p-005",
            "内力", "game_localization",
            "武学概念，体内修行的真气力量，可外放伤敌亦可运功疗伤",
            [("internal energy", "project_glossary")],
        ),
        _entry(
            "demo-p-006",
            "门派", "game_localization",
            "武侠世界观中因武学传承形成的师门组织，各有立场与恩怨",
            [("sect", "project_glossary")],
        ),
        _entry(
            "demo-p-007",
            "走火入魔", "game_localization",
            "修炼内功时气息失控引发的精神与身体反噬，武侠经典桥段",
            [("qi deviation", "project_glossary")],
        ),
        _entry(
            "demo-p-008",
            "镖局", "game_localization",
            "古代受雇护送财物旅途安全的商业武装机构",
            [("armed escort agency", "project_glossary")],
        ),
        _entry(
            "demo-p-009",
            "闭关", "game_localization",
            "武者闭门谢客、专注修炼以求突破的行为",
            [("secluded cultivation", "project_glossary")],
        ),
        _entry(
            "demo-p-010",
            "武林大会", "literary_subtitle",
            "各门派齐聚公开比武较量的武林盛事",
            [("the Grand Martial Assembly", "project_glossary")],
        ),
        _entry(
            "demo-p-011",
            "大侠", "literary_subtitle",
            "对武艺高强、行侠仗义者的尊称，含敬意",
            [("the chivalrous hero", "project_glossary")],
        ),
        _entry(
            "demo-p-012",
            "女侠", "literary_subtitle",
            "对武艺高强、行侠仗义女性的尊称",
            [("female knight-errant", "project_glossary")],
        ),
        _entry(
            "demo-p-013",
            "侠义精神", "literary_subtitle",
            "武侠文化的核心价值：扶危济困、言出必行、舍己为人",
            [("the spirit of chivalry", "project_glossary")],
        ),
        _entry(
            "demo-p-014",
            "快意恩仇", "literary_subtitle",
            "恩怨分明、有仇报仇有恩报恩的江湖处世准则",
            [("paying debts of honor", "project_glossary")],
        ),
        _entry(
            "demo-p-015",
            "国潮", "brand_commercial",
            "融合中国传统文化元素与当代设计的新消费潮流",
            [("China-chic", "project_glossary")],
        ),
        _entry(
            "demo-p-016",
            "老字号", "brand_commercial",
            "历史悠久、信誉卓著且沿用至今的知名品牌",
            [("time-honored brand", "project_glossary")],
        ),
        _entry(
            "demo-p-017",
            "匠心", "brand_commercial",
            "对工艺精益求精的专注精神，品牌文案高频词",
            [("craftsmanship spirit", "project_glossary")],
        ),
        _entry(
            "demo-p-018",
            "功夫茶", "brand_commercial",
            "潮汕闽粤一带精工冲泡的品茶技艺与待客之道",
            [("gongfu tea", "project_glossary")],
        ),
        _entry(
            "demo-p-019",
            "非物质文化遗产", "news_media",
            "联合国教科文组织非遗框架下的官方概念，外宣高频词",
            [("intangible cultural heritage", "project_glossary")],
        ),
        _entry(
            "demo-p-020",
            "春晚", "news_media",
            "央视除夕联欢晚会简称，全球观看人数最多的综艺晚会",
            [("the Spring Festival Gala", "project_glossary")],
        ),
        _entry(
            "demo-p-021",
            "天下大同", "news_media",
            "儒家理想中的大同社会，时政外宣常见引用",
            [("universal harmony", "project_glossary")],
        ),
        _entry(
            "demo-p-022",
            "民以食为天", "news_media",
            "谚语，强调饮食与民生之于国家的首要地位",
            [("food is the first necessity of the people", "project_glossary")],
        ),
        _entry(
            "demo-p-023",
            "售后服务", "corporate_docs",
            "产品交付后持续提供的支持与保障，企业文档标准词",
            [("after-sales service", "project_glossary")],
        ),
        _entry(
            "demo-p-024",
            "营业执照", "corporate_docs",
            "市场监管机关颁发的经营许可法定凭证",
            [("business license", "project_glossary")],
        ),
        _entry(
            "demo-p-025",
            "企业官网", "corporate_docs",
            "企业对外的官方站点，区别于电商平台的店铺页",
            [("corporate website", "project_glossary")],
        ),
        _entry(
            "demo-p-026",
            "质量管理体系认证", "corporate_docs",
            "企业通过标准化质量管理体系的第三方认证证明",
            [("quality management system certification", "project_glossary")],
        ),
        _entry(
            "demo-p-027",
            "那达慕", "ethnic_culture_outreach",
            "蒙古族传统盛会，集赛马、摔跤、射箭三项竞技于一体",
            [("Naadam", "project_glossary")],
        ),
        _entry(
            "demo-p-028",
            "火把节", "ethnic_culture_outreach",
            "彝族、白族等民族的传统节日，燃点火把驱邪祈丰",
            [("the Torch Festival", "project_glossary")],
        ),
        _entry(
            "demo-p-029",
            "苗绣", "ethnic_culture_outreach",
            "苗族世代相传的刺绣技艺，国家级非物质文化遗产",
            [("Miao embroidery", "project_glossary")],
        ),
        _entry(
            "demo-p-030",
            "长桌宴", "ethnic_culture_outreach",
            "侗族苗寨待客的最高礼节，数十米长桌宾主共宴",
            [("the Long-table Feast", "project_glossary")],
        ),
    ]


# ---------------------------------------------------------------------------
# 内置小通通用库词条（project_id = NULL 的跨项目共享库）
# ---------------------------------------------------------------------------

def _builtin_shared_entries() -> list[GlossaryEntry]:
    return [
        # -- 灭字堂：小通通用库译法（对照 seed 第三条），与项目库译法构成真实冲突 --
        _entry(
            "22222222-2222-2222-2222-222222222223",
            "灭字堂", "game_localization",
            "跨项目通用词条：意为终结之地",
            [("the 'Reaper's Den'", "xiaotong_shared_glossary")],
        ),
    ]


# ---------------------------------------------------------------------------
# 用户新增词条：JSON 文件持久化（无数据库环境的轻量方案）
# ---------------------------------------------------------------------------

def _load_user_entries() -> list[dict]:
    if not _USER_STORE_PATH.exists():
        return []
    try:
        data = json.loads(_USER_STORE_PATH.read_text(encoding="utf-8"))
        return data if isinstance(data, list) else []
    except (json.JSONDecodeError, OSError) as e:
        logger.warning("用户术语库文件读取失败（将忽略已存词条）：%s", e)
        return []


def _save_user_entries(entries: list[dict]) -> None:
    _USER_STORE_PATH.write_text(
        json.dumps(entries, ensure_ascii=False, indent=2), encoding="utf-8"
    )


def add_demo_term(
    source_term: str,
    translation_text: str,
    definition: str = "",
    category: str = "game_localization",
    target_library: str = "project",
) -> dict:
    """
    新增一条词条到演示术语库（POST /api/glossary/add 的底层实现）。

    - target_library: "project"（项目库，默认）/ "shared"（小通通用库）
    - 返回新增词条的序列化形状（与 list_all_entries 的元素一致）
    - 同名词条：项目库内以新译法覆盖旧译法（更新语义），通用库同理
    """
    with _USER_STORE_LOCK:
        entries = _load_user_entries()
        # 同库同名 → 更新（保留原 id）；否则新增
        existing = next(
            (e for e in entries if e["source_term"] == source_term and e["library"] == target_library),
            None,
        )
        entry_id = existing["id"] if existing else f"user-{target_library}-{uuid.uuid4().hex[:12]}"
        record = {
            "id": entry_id,
            "source_term": source_term,
            "category": category if category in CATEGORY_LABELS else "game_localization",
            "definition": definition or "",
            "translation": translation_text,
            "library": target_library,
        }
        if existing:
            entries = [e for e in entries if e is not existing]
        entries.append(record)
        _save_user_entries(entries)

    logger.info("演示术语库新增/更新词条：%s → %s（%s 库）",
                source_term, translation_text, target_library)
    return serialize_entry(_record_to_entry(record), library=target_library)


def _record_to_entry(record: dict) -> GlossaryEntry:
    """用户词条记录 → GlossaryEntry（形状与数据库读出的一致）。"""
    source_ref = (
        "project_glossary" if record["library"] == "project"
        else "xiaotong_shared_glossary"
    )
    return GlossaryEntry(
        id=record["id"],
        source_term=record["source_term"],
        category=record["category"],
        status="confirmed",
        translations=[
            GlossaryTranslation(text=record["translation"], source_ref=source_ref, is_primary=True)
        ],
        definition=record["definition"],
    )


def serialize_entry(entry: GlossaryEntry, library: str) -> dict:
    """GlossaryEntry → 搜索/列表接口的响应形状（含领域中文标签）。"""
    return {
        "id": entry.id,
        "term": entry.source_term,
        "category": entry.category,
        "category_label": CATEGORY_LABELS.get(entry.category, entry.category),
        "definition": entry.definition or "",
        "library": library,
        "translations": [
            {"text": t.text, "source_ref": t.source_ref, "is_primary": t.is_primary}
            for t in entry.translations
        ],
    }


def list_all_entries() -> list[dict]:
    """全量词条列表（内置 + 用户新增），供 /api/glossary/search 空查询返回。"""
    results: list[dict] = []
    for e in _builtin_project_entries() + _user_project_entries():
        results.append(serialize_entry(e, library="project"))
    for e in _builtin_shared_entries() + _user_shared_entries():
        results.append(serialize_entry(e, library="shared"))
    return results


def _user_project_entries() -> list[GlossaryEntry]:
    return [_record_to_entry(r) for r in _load_user_entries() if r["library"] == "project"]


def _user_shared_entries() -> list[GlossaryEntry]:
    return [_record_to_entry(r) for r in _load_user_entries() if r["library"] == "shared"]


def get_demo_glossaries() -> tuple[dict[str, GlossaryEntry], dict[str, GlossaryEntry]]:
    """
    返回 (project_glossary, shared_glossary) 两个字典，
    形状与 glossary_repository.load_project_and_shared_glossaries() 的返回值一致：
    key 是 source_term，value 是组装好的 GlossaryEntry。
    """
    project_glossary: dict[str, GlossaryEntry] = {}
    for e in _builtin_project_entries() + _user_project_entries():
        project_glossary[e.source_term] = e

    shared_glossary: dict[str, GlossaryEntry] = {}
    for e in _builtin_shared_entries() + _user_shared_entries():
        shared_glossary[e.source_term] = e

    return project_glossary, shared_glossary
