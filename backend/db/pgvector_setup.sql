-- db/pgvector_setup.sql
--
-- 启用 pgvector 插件，建向量索引（术语库 embedding 检索用）
-- 对照文档：小通 · 后端文件总览清单.docx → 模块1 · db/pgvector_setup.sql
--          小通 · 后端文件总览清单.docx → 四、尚未定案部分
--          "术语库检索引擎的语义检索策略（召回范围、相似度阈值）——
--           技术选型已定（pgvector + 阿里云百炼 text-embedding-v4），
--           但检索策略本身需要单独讨论"
--
-- 重要边界说明：本文件只做"启用扩展 + 建表存 embedding 向量"这件事，
-- 不包含任何检索策略（如相似度阈值、召回数量、混合检索排序逻辑）——
-- 那些属于 terminology/retrieval.py 的职责，且策略本身还没讨论定案，
-- retrieval.py 目前也还没写。这个文件先把"能存向量"这个前提条件准备好，
-- 不代表检索功能已经可用。

BEGIN;

CREATE EXTENSION IF NOT EXISTS vector;

-- 阿里云百炼 text-embedding-v4 的输出维度是 1024
-- （若后续更换模型或版本导致维度变化，这里的 VECTOR(1024) 需要同步修改，
-- 且已存量的 embedding 数据需要全部重新生成，这是向量检索方案的已知代价，
-- 不是本文件能规避的问题）
CREATE TABLE term_embeddings (
    id              UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    term_entry_id   UUID NOT NULL REFERENCES term_entries(id) ON DELETE CASCADE,

    -- 对哪个字段做的 embedding：source_term 本身，还是 source_term+definition
    -- 拼接后的文本——具体拼接策略属于检索策略的一部分，未定案，这里先
    -- 用一个字段记录"这条向量是基于什么文本算出来的"，保留可追溯性，
    -- 不预设检索时一定只用某一种拼接方式
    embedding_source_text  TEXT NOT NULL,
    embedding               VECTOR(1024) NOT NULL,

    created_at      TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX idx_term_embeddings_entry ON term_embeddings (term_entry_id);

-- 向量索引本身（如 HNSW 或 IVFFlat）故意不在这里建——索引类型与参数
-- （如 HNSW 的 m / ef_construction，或 IVFFlat 的 lists 数量）需要根据
-- 实际词条规模和检索策略一起决定，过早建一个参数瞎猜的索引，规模上来后
-- 可能需要推倒重建，不如等 retrieval.py 的检索策略定案后再一并决定。
-- 届时补一条类似：
--   CREATE INDEX idx_term_embeddings_vector ON term_embeddings
--     USING hnsw (embedding vector_cosine_ops);
-- 到那时再根据实际选定的相似度度量方式（余弦/欧氏/内积）调整 ops class。

COMMIT;
