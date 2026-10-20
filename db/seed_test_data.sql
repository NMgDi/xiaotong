-- seed_test_data.sql
--
-- 插入测试数据：燕云十六声项目 + 御赐金牌（单一命中）+ 灭字堂（项目库/通用库冲突）
-- 对照前端 xiaotong-v0_5_0.html 的 msg2 / msgDemoConflict 演示数据
--
-- 用 .sql 文件而不是在 Windows cmd 里直接拼多行 -c 参数，
-- 是为了避免 cmd 对换行符、单引号转义的处理在实测中出现不可靠的情况
-- （之前几次 docker exec -c 多行插入，实际执行结果与预期不符）。

BEGIN;

INSERT INTO projects (id, name)
VALUES ('11111111-1111-1111-1111-111111111111', '燕云十六声')
ON CONFLICT (id) DO NOTHING;

-- 御赐金牌：仅项目库命中，单一确定译法
INSERT INTO term_entries (id, project_id, category, status, source_term, definition)
VALUES (
    '22222222-2222-2222-2222-222222222221',
    '11111111-1111-1111-1111-111111111111',
    'game_localization',
    'confirmed',
    '御赐金牌',
    '皇权在江湖中的具象延伸，持牌者所到之处享见驾之礼'
)
ON CONFLICT (id) DO NOTHING;

INSERT INTO term_translations (id, term_entry_id, text, source_ref, is_primary, sort_order)
VALUES (
    '33333333-3333-3333-3333-333333333331',
    '22222222-2222-2222-2222-222222222221',
    'Imperial Golden Token',
    'project_glossary',
    true,
    0
)
ON CONFLICT (id) DO NOTHING;

-- 灭字堂：项目库译法
INSERT INTO term_entries (id, project_id, category, status, source_term, definition)
VALUES (
    '22222222-2222-2222-2222-222222222222',
    '11111111-1111-1111-1111-111111111111',
    'game_localization',
    'confirmed',
    '灭字堂',
    '通灭山庄旗下的执行机构'
)
ON CONFLICT (id) DO NOTHING;

INSERT INTO term_translations (id, term_entry_id, text, source_ref, is_primary, sort_order)
VALUES (
    '33333333-3333-3333-3333-333333333332',
    '22222222-2222-2222-2222-222222222222',
    'the ''Hall of Ending''',
    'project_glossary',
    true,
    0
)
ON CONFLICT (id) DO NOTHING;

-- 灭字堂：小通通用库译法（project_id 为 NULL），与项目库译法不同，构成真实冲突
INSERT INTO term_entries (id, project_id, category, status, source_term, definition)
VALUES (
    '22222222-2222-2222-2222-222222222223',
    NULL,
    'game_localization',
    'confirmed',
    '灭字堂',
    '跨项目通用词条：意为终结之地'
)
ON CONFLICT (id) DO NOTHING;

INSERT INTO term_translations (id, term_entry_id, text, source_ref, is_primary, sort_order)
VALUES (
    '33333333-3333-3333-3333-333333333333',
    '22222222-2222-2222-2222-222222222223',
    'the ''Reaper''''s Den''',
    'xiaotong_shared_glossary',
    true,
    0
)
ON CONFLICT (id) DO NOTHING;

COMMIT;

-- 跑完这个文件后，紧接着会自动打印验证结果，不需要你再手动查一次
SELECT source_term, project_id FROM term_entries ORDER BY source_term, project_id NULLS FIRST;
