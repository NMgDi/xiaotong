"""
terminology/glossary_repository.py

术语库的真实数据库读取层——把 db/schema.sql 建好的表，读成
terminology/glossary_query.py 需要的 GlossaryEntry 字典形状。
对照文档：本轮讨论（2026-09-04）新增，用于替换 api/routes_generate.py
         里原本的占位实现 _load_glossaries()

职责边界：
- 只负责"从数据库读出词条、组装成 GlossaryEntry"，不做任何查询判定逻辑
  （单一命中/冲突/未命中的判断仍然是 glossary_query.py 的职责，这里
  只是把数据从数据库形式转换成 glossary_query.py 期望的内存字典形式）
- 不做写入/更新——术语库的增删改属于 api/routes_glossary.py（模块6，
  尚未实现）的职责，本文件目前只读
- 连接方式用同步的 psycopg（不是异步），因为 orchestrator.py 目前的
  调用链路本身是同步的（qwen_client.py 用同步的 openai SDK），为了
  避免同步/异步混用的复杂度，这一层也保持同步，等未来整体转向异步框架
  时再一并处理，不在这里单独引入不一致的并发模型
"""

# ---------------------------------------------------------------------------
# 2026-09-10 v1.0.1 修复：注解惰性求值
# ---------------------------------------------------------------------------
# 本模块把 psycopg 设计为「可选依赖」（未配置 DATABASE_URL 的演示环境
# 不需要安装）。但函数签名里的 `conn: psycopg.Connection` 注解会在
# 导入时求值——psycopg 为 None 时直接 AttributeError，整个服务无法启动。
# `from __future__ import annotations` 让所有注解延迟为字符串，
# 未安装 psycopg 的环境即可正常走演示模式。
from __future__ import annotations

import os
import logging
from contextlib import contextmanager

# ---------------------------------------------------------------------------
# 2026-09-07 平台接入改动：psycopg 改为可选依赖
# ---------------------------------------------------------------------------
# 未配置 DATABASE_URL 的演示环境下不需要 psycopg；改成可选导入后，
# 没有装 psycopg 的环境也能启动服务走演示模式。真实数据库路径
# （配置了 DATABASE_URL）的行为与原实现完全一致。
try:
    import psycopg
    from psycopg.rows import dict_row
except ImportError:  # pragma: no cover - 演示模式下无 psycopg
    psycopg = None
    dict_row = None

from terminology.glossary_query import GlossaryEntry, GlossaryTranslation

logger = logging.getLogger("xiaotong.glossary_repository")


class GlossaryRepositoryError(Exception):
    """数据库读取失败时的统一异常，包装底层 psycopg 异常"""
    pass


def _is_postgres_dsn(dsn: str | None) -> bool:
    """
    2026-09-07 平台接入改动（新增辅助函数）：
    判断 DATABASE_URL 是否为 PostgreSQL 连接串。
    某些托管环境（如本沙箱）会给所有进程预置一个指向 SQLite 文件的
    DATABASE_URL（供 Prisma 等使用，形如 file:/path/to/db），那不是
    本服务能用的 PostgreSQL——这种情况下走演示模式，而不是拿着
    SQLite 路径去连 psycopg 报一堆费解的连接错误。
    """
    if not dsn:
        return False
    return dsn.strip().lower().startswith(("postgres://", "postgresql://"))


@contextmanager
def _get_connection():
    """
    从环境变量 DATABASE_URL 读取连接串。与 qwen_client.py 的
    DASHSCOPE_API_KEY 同样的原则：不作为函数参数传入、不硬编码，
    从环境变量读取，避免连接串（可能含密码）意外出现在日志或调用栈里。

    格式示例：postgresql://user:password@host:5432/xiaotong
    """
    dsn = os.environ.get("DATABASE_URL")
    if not dsn:
        raise GlossaryRepositoryError(
            "环境变量 DATABASE_URL 未设置——请检查部署环境的环境变量配置。"
        )
    if psycopg is None:
        raise GlossaryRepositoryError(
            "已配置 DATABASE_URL 但未安装 psycopg——请先安装 psycopg[binary]。"
        )
    try:
        conn = psycopg.connect(dsn, row_factory=dict_row)
    except psycopg.OperationalError as e:
        raise GlossaryRepositoryError(f"数据库连接失败：{e}") from e

    try:
        yield conn
    finally:
        conn.close()


def load_project_and_shared_glossaries(
    project_id: str,
) -> tuple[dict[str, GlossaryEntry], dict[str, GlossaryEntry]]:
    """
    对照 api/routes_generate.py 原本的占位函数 _load_glossaries()，
    这是它的真实实现：给定项目 ID，分别查出该项目的专属词条（project_id 匹配）
    与小通通用库词条（project_id IS NULL），返回两个字典，key 是
    source_term，value 是完整组装好的 GlossaryEntry（含 translations 列表）。

    返回的两个字典形状与 glossary_query.query_glossaries() 的入参完全一致，
    调用方（api/routes_generate.py）拿到后可以直接传给 orchestrator，
    不需要任何转换。

    抛出：GlossaryRepositoryError（连接失败、查询失败）

    2026-09-07 平台接入改动：未配置 DATABASE_URL 时不再抛错，而是退回到
    demo_glossary_data 提供的内存演示术语库（内容 100% 来自
    db/seed_test_data.sql），保证「单一命中/双库冲突/未命中 fallback」
    三种术语场景在无数据库环境也能完整演示。配置了 DATABASE_URL 后，
    本分支不生效，一切以真实数据库为准。
    """
    if not _is_postgres_dsn(os.environ.get("DATABASE_URL")):
        logger.info(
            "未配置 PostgreSQL 格式的 DATABASE_URL，使用内置演示术语库"
            "（数据源：db/seed_test_data.sql）；配置后自动切换真实数据库"
        )
        from terminology.demo_glossary_data import get_demo_glossaries

        return get_demo_glossaries()

    with _get_connection() as conn:
        try:
            project_entries = _load_glossary_by_project_filter(conn, project_id=project_id)
            shared_entries = _load_glossary_by_project_filter(conn, project_id=None)
        except psycopg.Error as e:
            raise GlossaryRepositoryError(f"术语库查询失败：{e}") from e

    return project_entries, shared_entries


def _load_glossary_by_project_filter(
    conn: psycopg.Connection, project_id: str | None
) -> dict[str, GlossaryEntry]:
    """
    project_id 为 None 时查小通通用库（对应 SQL 里 project_id IS NULL），
    否则查该项目专属库。

    两次查询（词条主表 + 译法关联表）分开做，而不是用一次 JOIN + 应用层
    分组——理由：term_translations 是一对多关系，JOIN 后主表字段会因为
    "一个词条有几条译法"而重复多行，需要在应用层做分组还原成
    "一个词条对应一个 translations 列表"，这个分组逻辑无论如何都要写，
    不如干脆用两次查询 + Python 字典分组来得直白，可读性优于省一次
    数据库往返带来的性能收益（词条数量级不大，多一次查询的开销可以接受；
    如果未来术语库规模变得很大，这里可以优化成 JOIN + 分组，但那是
    性能优化阶段的事，不是当前打通链路阶段该操心的）
    """
    project_filter_sql = "project_id = %s" if project_id is not None else "project_id IS NULL"
    params = (project_id,) if project_id is not None else ()

    with conn.cursor() as cur:
        cur.execute(
            f"""
            SELECT id, source_term, category, status, definition
            FROM term_entries
            WHERE {project_filter_sql}
            """,
            params,
        )
        entry_rows = cur.fetchall()

        if not entry_rows:
            return {}

        entry_ids = [row["id"] for row in entry_rows]
        cur.execute(
            """
            SELECT term_entry_id, text, source_ref, is_primary, sort_order
            FROM term_translations
            WHERE term_entry_id = ANY(%s)
            ORDER BY term_entry_id, sort_order
            """,
            (entry_ids,),
        )
        translation_rows = cur.fetchall()

    translations_by_entry: dict[str, list[GlossaryTranslation]] = {}
    for row in translation_rows:
        translations_by_entry.setdefault(row["term_entry_id"], []).append(
            GlossaryTranslation(
                text=row["text"],
                source_ref=row["source_ref"],
                is_primary=row["is_primary"],
            )
        )

    result: dict[str, GlossaryEntry] = {}
    for row in entry_rows:
        entry = GlossaryEntry(
            id=str(row["id"]),
            source_term=row["source_term"],
            category=row["category"],
            status=row["status"],
            translations=translations_by_entry.get(row["id"], []),
            definition=row["definition"] or "",
        )
        # 理论上 source_term 在同一个 project_id 范围内应该唯一（否则
        # glossary_query.py 的字典查找方式本身就会丢词条），这里不做
        # 唯一性校验——如果数据库里确实出现了重复，用后面查到的覆盖前面的，
        # 不静默报错也不崩溃，但这种情况理应在写入术语库时就被约束住
        # （数据库层面加唯一索引），而不是在读取时才发现，这属于
        # db/schema.sql 未来可能需要补充的约束，不是本文件该负责修复的
        result[row["source_term"]] = entry

    return result
