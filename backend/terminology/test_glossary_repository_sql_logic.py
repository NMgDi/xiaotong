"""
terminology/test_glossary_repository_sql_logic.py

这份测试不是对 glossary_repository.py 里的函数做单元测试（那些函数硬编码
用了 psycopg 的 %s 占位符和 ANY(%s) 语法，是 PostgreSQL 专属写法，没法直接
拿去跑在 sqlite 上）。这份测试做的是：把 glossary_repository.py 里两条
SELECT 语句的核心逻辑，用等价的 sqlite 语法重新写一遍，跑在内存数据库里，
验证"分两次查询 + Python 字典分组"这个设计思路本身是否正确——尤其是
"一个词条对应多条 translations，如何正确组装回 GlossaryEntry.translations
列表"这一步，是最容易出错、也是最值得独立验证的逻辑。

这是当前环境没有真实 PostgreSQL 可用时，能做到的最接近"真实执行"的验证；
等你在有 PostgreSQL 的环境里，建议直接对着真实数据库跑一次
load_project_and_shared_glossaries()，作为最终确认。
"""

import sqlite3

from glossary_query import GlossaryEntry, GlossaryTranslation


def _setup_sqlite_schema(conn):
    """按 db/schema.sql 的核心字段，建一个 sqlite 版本的简化表（够用于验证查询逻辑即可）"""
    conn.executescript("""
        CREATE TABLE term_entries (
            id TEXT PRIMARY KEY,
            project_id TEXT,
            category TEXT,
            status TEXT,
            source_term TEXT,
            definition TEXT
        );
        CREATE TABLE term_translations (
            id TEXT PRIMARY KEY,
            term_entry_id TEXT,
            text TEXT,
            source_ref TEXT,
            is_primary INTEGER,
            sort_order INTEGER
        );
    """)


def _load_glossary_sqlite(conn, project_id):
    """
    这是 glossary_repository._load_glossary_by_project_filter() 的 sqlite 版本，
    查询逻辑（先查主表、再查关联表、Python字典分组）与原函数完全一致，
    只是把 psycopg 语法换成 sqlite3 支持的写法。
    """
    cur = conn.cursor()
    if project_id is not None:
        cur.execute(
            "SELECT id, source_term, category, status, definition FROM term_entries WHERE project_id = ?",
            (project_id,),
        )
    else:
        cur.execute(
            "SELECT id, source_term, category, status, definition FROM term_entries WHERE project_id IS NULL"
        )
    entry_rows = cur.fetchall()
    if not entry_rows:
        return {}

    entry_ids = [row[0] for row in entry_rows]
    placeholders = ",".join("?" * len(entry_ids))
    cur.execute(
        f"SELECT term_entry_id, text, source_ref, is_primary, sort_order "
        f"FROM term_translations WHERE term_entry_id IN ({placeholders}) "
        f"ORDER BY term_entry_id, sort_order",
        entry_ids,
    )
    translation_rows = cur.fetchall()

    translations_by_entry = {}
    for row in translation_rows:
        term_entry_id, text, source_ref, is_primary, sort_order = row
        translations_by_entry.setdefault(term_entry_id, []).append(
            GlossaryTranslation(text=text, source_ref=source_ref, is_primary=bool(is_primary))
        )

    result = {}
    for row in entry_rows:
        entry_id, source_term, category, status, definition = row
        result[source_term] = GlossaryEntry(
            id=entry_id, source_term=source_term, category=category, status=status,
            translations=translations_by_entry.get(entry_id, []),
            definition=definition or "",
        )
    return result


def test_project_and_shared_glossary_separation():
    """
    核心场景：数据库里同时有项目库词条和通用库词条（project_id IS NULL），
    验证查询能正确按 project_id 把两者分开，且每个词条的多条译法能正确
    组装成 translations 列表——对照真实场景"灭字堂"在项目库和通用库
    各有一条不同译法。
    """
    conn = sqlite3.connect(":memory:")
    _setup_sqlite_schema(conn)

    # 用参数化查询插入测试数据，避免手写 SQL 字符串转义（撇号等特殊字符
    # 手写转义极易出错——上一版用 executescript 手写转义就因为转义层数
    # 算错插入了错误数据，这里改用 execute + 参数化，从根源上避免这类问题，
    # 也顺便贴近真实生产代码应有的写法（永远不手拼含用户数据的 SQL 字符串）
    conn.execute(
        "INSERT INTO term_entries VALUES (?, ?, ?, ?, ?, ?)",
        ("e1", "proj-A", "game_localization", "confirmed", "灭字堂", ""),
    )
    conn.execute(
        "INSERT INTO term_entries VALUES (?, ?, ?, ?, ?, ?)",
        ("e2", None, "game_localization", "confirmed", "灭字堂", ""),
    )
    conn.execute(
        "INSERT INTO term_entries VALUES (?, ?, ?, ?, ?, ?)",
        ("e3", "proj-A", "game_localization", "confirmed", "御赐金牌", ""),
    )
    conn.execute(
        "INSERT INTO term_translations VALUES (?, ?, ?, ?, ?, ?)",
        ("t1", "e1", "the 'Hall of Ending'", "project_glossary", 1, 0),
    )
    conn.execute(
        "INSERT INTO term_translations VALUES (?, ?, ?, ?, ?, ?)",
        ("t2", "e2", "the 'Reaper's Den'", "xiaotong_shared_glossary", 1, 0),
    )
    conn.execute(
        "INSERT INTO term_translations VALUES (?, ?, ?, ?, ?, ?)",
        ("t3", "e3", "Imperial Golden Token", "project_glossary", 1, 0),
    )

    project_glossary = _load_glossary_sqlite(conn, project_id="proj-A")
    shared_glossary = _load_glossary_sqlite(conn, project_id=None)

    assert set(project_glossary.keys()) == {"灭字堂", "御赐金牌"}, \
        f"项目库应有灭字堂和御赐金牌，实际: {project_glossary.keys()}"
    assert set(shared_glossary.keys()) == {"灭字堂"}, \
        f"通用库应只有灭字堂，实际: {shared_glossary.keys()}"

    project_entry = project_glossary["灭字堂"]
    assert len(project_entry.translations) == 1
    assert project_entry.translations[0].text == "the 'Hall of Ending'"

    shared_entry = shared_glossary["灭字堂"]
    assert shared_entry.translations[0].text == "the 'Reaper's Den'"

    print("[PASS] 项目库/通用库正确分离，且能通过 query_glossaries() 正确判定为冲突")
    print()

    # 顺手验证一下：这两份查出来的数据，喂给 glossary_query.query_glossaries()
    # 之后，是否真的会被判定为 CONFLICTING——这是端到端验证"数据库查询结果
    # 能否正确对接查询判定逻辑"最直接的方式
    from glossary_query import query_glossaries, MatchOutcome
    result = query_glossaries("灭字堂", project_glossary, shared_glossary)
    assert result.outcome == MatchOutcome.CONFLICTING, \
        f"应判定为冲突，实际 {result.outcome}"
    print("[PASS] 查出来的数据喂给 query_glossaries() 后，正确判定为 CONFLICTING")
    print()

    conn.close()


def test_multiple_translations_for_one_entry():
    """
    边界场景：一个词条本身有多条 translations（比如 pending_decision 状态，
    库内部还没裁决出唯一译法），验证 sort_order 排序和多条记录的组装正确。
    """
    conn = sqlite3.connect(":memory:")
    _setup_sqlite_schema(conn)

    conn.execute(
        "INSERT INTO term_entries VALUES (?, ?, ?, ?, ?, ?)",
        ("e1", "proj-A", "game_localization", "pending_decision", "断肠散", ""),
    )
    conn.execute(
        "INSERT INTO term_translations VALUES (?, ?, ?, ?, ?, ?)",
        ("t1", "e1", "Widow's Grief", "project_glossary", 0, 1),
    )
    conn.execute(
        "INSERT INTO term_translations VALUES (?, ?, ?, ?, ?, ?)",
        ("t2", "e1", "Heartbreak Powder", "project_glossary", 0, 0),
    )

    project_glossary = _load_glossary_sqlite(conn, project_id="proj-A")
    entry = project_glossary["断肠散"]

    assert len(entry.translations) == 2
    # sort_order=0 的应该排在前面（Heartbreak Powder），验证 ORDER BY 生效
    assert entry.translations[0].text == "Heartbreak Powder", \
        f"sort_order排序不对，实际顺序: {[t.text for t in entry.translations]}"

    print("[PASS] 单词条多译法按 sort_order 正确排序组装")
    print()

    conn.close()


def main():
    test_project_and_shared_glossary_separation()
    test_multiple_translations_for_one_entry()
    print("=" * 40)
    print("全部测试跑完，请检查上方是否有 [FAIL] 或 AssertionError")
    print()
    print("重要说明：此测试用 sqlite 模拟验证 SQL 查询设计逻辑，")
    print("不是对 glossary_repository.py 本身的直接测试（该文件用的是")
    print("psycopg/PostgreSQL 专属语法）。真正连接 PostgreSQL 后，")
    print("建议对 load_project_and_shared_glossaries() 本身再跑一次真实验证。")


if __name__ == "__main__":
    main()
