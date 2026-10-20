-- db/schema.sql
--
-- 术语库表 · 对照 glossary-schema.json 的 term / character / faction 三种 entry_types
-- 对照文档：小通 · 后端文件总览清单.docx → 模块1 · db/schema.sql
--
-- 设计原则：
-- - 字段命名、取值范围严格对照 glossary-schema.json 定义，不额外发明字段，
--   也不遗漏字段——这份 schema.sql 是 glossary-schema.json 这份"设计图纸"
--   的真正落地，两者必须保持一一对应，将来 glossary-schema.json 若修订，
--   这里也要跟着改
-- - translations / forbidden_translations 在 json schema 里是"数组"字段，
--   关系型数据库不能直接存数组（虽然 PostgreSQL 支持 JSONB，但这两个字段
--   后续需要被结构化查询——比如"查某条术语的所有候选译法及其 is_primary
--   标记"——用独立的关联表比塞进 JSONB 更适合，也更贴近术语查询的实际
--   访问模式，所以拆成 term_translations / term_forbidden_translations
--   两张关联表，而不是塞进主表的 JSONB 列
-- - character / faction 的 relationships 数组同理拆成关联表
-- - 小通通用术语库（shared_glossary）与项目术语库共用同一套表结构，
--   用 project_id 是否为 NULL 区分：NULL 表示这是通用库词条，非 NULL
--   表示这是某个具体项目的专属词条（对照 glossary-schema.json
--   shared_glossary._comment："结构复用上述 entry_types，唯一区别是
--   不挂靠单一项目"）

BEGIN;

-- gen_random_uuid() 依赖 pgcrypto 扩展（PostgreSQL 13+ 也可用内置的
-- gen_random_uuid()，但为兼容更早版本 / 部分托管环境未默认开启该内置函数，
-- 这里显式启用 pgcrypto，确保下面所有表的 UUID 主键默认值能正常工作）
CREATE EXTENSION IF NOT EXISTS pgcrypto;

-- ===========================================================================
-- 项目表（最简形式，先只放 orchestrator.py / glossary_query.py 需要的字段；
-- 项目背景说明、风格指南等字段留给 style/style_guide_service.py 落地时
-- 再补充对应的表，这里不预先加一堆当前用不上的列）
-- ===========================================================================
CREATE TABLE projects (
    id            UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    name          TEXT NOT NULL,
    created_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at    TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- ===========================================================================
-- 六大门类 · 对照 glossary-schema.json categories
-- 用固定表而不是纯枚举类型，是因为每个门类还带 label_zh/label_en/weight_tier
-- 等展示用字段，且未来门类本身可能需要增补（json 里 open_questions 提到
-- ethnic_culture_outreach 若判断有长期订购潜力需要扩展）——固定表比数据库
-- 枚举类型更容易在不停机迁移的情况下增删一项
-- ===========================================================================
CREATE TABLE categories (
    key           TEXT PRIMARY KEY,  -- 如 'game_localization'，对照 json 的 key
    label_zh      TEXT NOT NULL,
    label_en      TEXT NOT NULL,
    weight_tier   TEXT NOT NULL CHECK (weight_tier IN ('primary', 'secondary'))
);

INSERT INTO categories (key, label_zh, label_en, weight_tier) VALUES
    ('game_localization',       '游戏本地化',            'Game Localization',                       'primary'),
    ('brand_commercial',        '品牌 / 商业文案出海',    'Brand & Commercial Copy',                 'primary'),
    ('news_media',              '新闻媒体 / 外宣文稿',    'News Media & Official Communication',      'primary'),
    ('literary_subtitle',       '文学 / 影视字幕',        'Literary & Subtitle Translation',          'primary'),
    ('corporate_docs',          '企业官网 / 产品文档出海', 'Corporate Website & Product Documentation','primary'),
    ('ethnic_culture_outreach', '民族文化外宣',           'Ethnic & Cultural Heritage Outreach',      'secondary');

-- ===========================================================================
-- 术语词条主表 · 对照 glossary-schema.json entry_types.term.fields
-- ===========================================================================
CREATE TABLE term_entries (
    id              UUID PRIMARY KEY DEFAULT gen_random_uuid(),

    -- project_id 为 NULL 表示这是"小通通用术语库"（shared_glossary）的词条，
    -- 非 NULL 表示这是某个具体项目自建的专属词条——这是本表设计里唯一
    -- 没有直接对应 json schema 字段、但为了承载"项目库 vs 通用库"这个
    -- 概念而新增的字段，理由见文件顶部说明
    project_id      UUID REFERENCES projects(id) ON DELETE CASCADE,

    category        TEXT NOT NULL REFERENCES categories(key),
    subcategory     TEXT,  -- 对照 subcategory_namespace，先不建外键约束表——
                            -- json 里明确说子分类命名尽量跨门类复用同一命名空间，
                            -- 但也允许门类专属子分类，用严格外键约束反而束缚了
                            -- 这种灵活性，先用自由文本，值的合法性交给应用层校验

    source_term     TEXT NOT NULL,
    status          TEXT NOT NULL CHECK (status IN ('confirmed', 'pending_decision')),

    definition      TEXT NOT NULL DEFAULT '',
    notes           TEXT NOT NULL DEFAULT '',

    created_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at      TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- 术语层查询（glossary_query.py）最核心的访问模式就是"给定 source_term +
-- project_id，查项目库和通用库各自的命中情况"，所以这个复合索引直接
-- 服务查询逻辑本身，不是泛泛地"给外键加索引"
-- 唯一性约束：同一个 project_id 范围内，source_term 不应重复——
-- terminology/glossary_query.py 与 glossary_repository.py 都假定
-- "给定 source_term + project_id，最多对应一条词条"，如果数据库允许
-- 重复，读取层会静默用后一条覆盖前一条，这是一个应该在写入时就被
-- 数据库拦下的错误，不该留到查询时才发现。
--
-- 用部分唯一索引（而非普通 UNIQUE 约束）处理 project_id 可能为 NULL
-- 的情况——PostgreSQL 里 UNIQUE 约束对 NULL 值不生效（多条 NULL 不算
-- 冲突），所以通用库（project_id IS NULL）那部分还需要单独一条
-- 唯一索引来约束 source_term 本身不重复。
CREATE UNIQUE INDEX idx_term_entries_unique_per_project
    ON term_entries (source_term, project_id) WHERE project_id IS NOT NULL;
CREATE UNIQUE INDEX idx_term_entries_unique_shared
    ON term_entries (source_term) WHERE project_id IS NULL;

CREATE INDEX idx_term_entries_lookup ON term_entries (source_term, project_id);
CREATE INDEX idx_term_entries_project ON term_entries (project_id);

-- context_examples 数组 · 对照 term.fields.context_examples
CREATE TABLE term_context_examples (
    id              UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    term_entry_id   UUID NOT NULL REFERENCES term_entries(id) ON DELETE CASCADE,
    example_text    TEXT NOT NULL,
    sort_order      INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX idx_term_context_examples_entry ON term_context_examples (term_entry_id);

-- translations 数组 · 对照 term.fields.translations
-- 这是 glossary_query.py 真正读取的核心表——单一命中/冲突判定
-- 全靠这张表的 is_primary 与跨库比对
CREATE TABLE term_translations (
    id              UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    term_entry_id   UUID NOT NULL REFERENCES term_entries(id) ON DELETE CASCADE,
    text            TEXT NOT NULL,
    source_ref      TEXT NOT NULL,  -- 如 "项目术语库" / "小通通用库" / "社群语料-音译派"
    is_primary      BOOLEAN NOT NULL DEFAULT false,
    sort_order      INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX idx_term_translations_entry ON term_translations (term_entry_id);

-- forbidden_translations 数组 · 对照 term.fields.forbidden_translations
CREATE TABLE term_forbidden_translations (
    id              UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    term_entry_id   UUID NOT NULL REFERENCES term_entries(id) ON DELETE CASCADE,
    text            TEXT NOT NULL,
    reason          TEXT NOT NULL
);
CREATE INDEX idx_term_forbidden_translations_entry ON term_forbidden_translations (term_entry_id);

-- ===========================================================================
-- character 词条 · 对照 glossary-schema.json entry_types.character
-- 供 game_localization 与 literary_subtitle 两个门类复用
-- ===========================================================================
CREATE TABLE character_entries (
    id                UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    project_id        UUID REFERENCES projects(id) ON DELETE CASCADE,
    category          TEXT NOT NULL REFERENCES categories(key)
                        CHECK (category IN ('game_localization', 'literary_subtitle')),

    name_source       TEXT NOT NULL,
    name_translation  TEXT NOT NULL,
    name_localized    BOOLEAN NOT NULL DEFAULT false,
    faction_id        UUID,  -- 关联 faction_entries.id，外键在下方 faction_entries
                              -- 建完后再补加（避免两表互相前向引用的建表顺序问题）
    speech_traits     TEXT NOT NULL DEFAULT '',

    created_at        TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at        TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX idx_character_entries_project ON character_entries (project_id);

-- ===========================================================================
-- faction 词条 · 对照 glossary-schema.json entry_types.faction
-- ===========================================================================
CREATE TABLE faction_entries (
    id                UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    project_id        UUID REFERENCES projects(id) ON DELETE CASCADE,
    category          TEXT NOT NULL REFERENCES categories(key),

    name_source       TEXT NOT NULL,
    name_translation  TEXT NOT NULL,
    stance_summary    TEXT NOT NULL DEFAULT '',

    created_at        TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at        TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX idx_faction_entries_project ON faction_entries (project_id);

-- 现在补上 character_entries.faction_id 的外键（faction_entries 已建好）
ALTER TABLE character_entries
    ADD CONSTRAINT fk_character_faction
    FOREIGN KEY (faction_id) REFERENCES faction_entries(id) ON DELETE SET NULL;

-- character.relationships 数组 · 对照 character.fields.relationships
CREATE TABLE character_relationships (
    id                    UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    character_id          UUID NOT NULL REFERENCES character_entries(id) ON DELETE CASCADE,
    target_character_id   UUID NOT NULL REFERENCES character_entries(id) ON DELETE CASCADE,
    relationship_type     TEXT NOT NULL,  -- 如"上下级"/"师徒"/"敌对"/"同僚"
    notes                 TEXT NOT NULL DEFAULT ''
);
CREATE INDEX idx_character_relationships_char ON character_relationships (character_id);

-- faction.relations_to_other_factions 数组 · 对照 faction.fields.relations_to_other_factions
CREATE TABLE faction_relations (
    id                  UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    faction_id          UUID NOT NULL REFERENCES faction_entries(id) ON DELETE CASCADE,
    target_faction_id   UUID NOT NULL REFERENCES faction_entries(id) ON DELETE CASCADE,
    relation_type       TEXT NOT NULL  -- 如"敌对"/"从属"/"中立"
);
CREATE INDEX idx_faction_relations_faction ON faction_relations (faction_id);

COMMIT;
