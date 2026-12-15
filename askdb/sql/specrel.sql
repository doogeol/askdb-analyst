-- 규격서의 레지스터·필드·절차·관계 (docs/design-spec-relations.md §4.1). 표는 specrel.build_all 이 채운다.
-- 모든 결과 행에 status, confidence, section, page, quote. rejected 는 창고에 들어오지 않는다.
-- 이름(대소문자 무시), 키(r:00170[0:0]) 또는 주소('00170h', '0x170') 로 찾는다.

-- 사용: SELECT * FROM docs.reg('00170h');  SELECT * FROM docs.reg('FOO_CONFIGURATION');
CREATE OR REPLACE MACRO docs.reg(wanted) AS TABLE
SELECT r.path, r.reg_key, printf('%05Xh', r.addr_lo) AS address, r.name AS register, r.access AS reg_access,
       f.field_key, CASE WHEN f.bit_hi = f.bit_lo THEN f.bit_hi::VARCHAR ELSE f.bit_hi || ':' || f.bit_lo END AS bits,
       f.name AS field, f.access, f.reserved, f.rev_min,
       (SELECT string_agg(v.value_text || ' = ' || v.meaning, '; ' ORDER BY v.line) FROM docs.field_values v
        WHERE v.source = f.source AND v.path = f.path AND v.field_key = f.field_key) AS "values",
       coalesce(f.status, r.status) AS status, coalesce(f.confidence, r.confidence) AS confidence,
       s.number AS section, coalesce(f.page, r.page) AS page, coalesce(f.quote, r.quote) AS quote, f.descr
FROM docs.regs r
LEFT JOIN docs.fields f ON f.source = r.source AND f.path = r.path AND f.reg_key = r.reg_key
LEFT JOIN docs.sections s ON s.source = r.source AND s.path = r.path AND s.section_id = r.section_id
WHERE upper(r.name) = upper(trim(wanted)) OR r.reg_key = trim(wanted)
   OR (docs.hex(wanted) IS NOT NULL AND r.addr_lo <= docs.hex(wanted) AND docs.hex(wanted) <= r.addr_hi)
ORDER BY r.path, r.addr_lo, f.bit_hi DESC;

-- 이름 -> 키 (필드, 레지스터, 절차). 다른 매크로가 쓴다.
CREATE OR REPLACE MACRO docs.rel_keys(wanted) AS TABLE
SELECT source, path, field_key AS key, name FROM docs.fields
WHERE upper(name) = upper(trim(wanted)) OR field_key = trim(wanted)
UNION ALL
SELECT source, path, reg_key, name FROM docs.regs
WHERE upper(name) = upper(trim(wanted)) OR reg_key = trim(wanted)
   OR (docs.hex(wanted) IS NOT NULL AND addr_lo <= docs.hex(wanted) AND docs.hex(wanted) <= addr_hi)
UNION ALL
SELECT source, path, proc_key, name FROM docs.procs
WHERE proc_key = trim(wanted) OR contains(lower(name), lower(trim(wanted)));

-- 키 -> 보여 줄 이름
CREATE OR REPLACE MACRO docs.rel_names() AS TABLE
SELECT source, path, field_key AS key, name FROM docs.fields
UNION ALL SELECT source, path, reg_key, name FROM docs.regs
UNION ALL SELECT source, path, proc_key, name FROM docs.procs
UNION ALL SELECT s.source, s.path, s.proc_key || '#' || s.step_no, p.name || ' ' || s.label
          FROM docs.proc_steps s JOIN docs.procs p USING (source, path, proc_key);

-- 사용: SELECT * FROM docs.field('FOO_ENABLE');  필드 1행 + 직접 간선(out: 이것이 필요로 하는 것, in: 이것에 달린 것)
CREATE OR REPLACE MACRO docs.field(wanted) AS TABLE
WITH k AS (SELECT * FROM docs.fields WHERE upper(name) = upper(trim(wanted)) OR field_key = trim(wanted))
SELECT k.path, 'field' AS role, NULL AS kind, k.field_key AS key, k.name, NULL AS cond, k.rev_min,
       k.status, k.confidence, s.number AS section, k.page, k.quote
FROM k LEFT JOIN docs.sections s ON s.source = k.source AND s.path = k.path AND s.section_id = k.section_id
UNION ALL
SELECT e.path, CASE WHEN e.from_key = k.field_key THEN 'out' ELSE 'in' END, e.kind,
       CASE WHEN e.from_key = k.field_key THEN e.to_key ELSE e.from_key END, n.name, e.cond, e.rev_min,
       e.status, e.confidence, s.number, e.page, e.quote
FROM k JOIN docs.edges e ON e.source = k.source AND e.path = k.path AND (e.from_key = k.field_key OR e.to_key = k.field_key)
LEFT JOIN docs.rel_names() n ON n.source = e.source AND n.path = e.path
      AND n.key = CASE WHEN e.from_key = k.field_key THEN e.to_key ELSE e.from_key END
LEFT JOIN docs.sections s ON s.source = e.source AND s.path = e.path AND s.section_id = e.section_id;

-- 닫힘: backward=false 이면 이것이 필요로 하는 것(deps), true 이면 이것에 달린 것(affects).
-- gated_by·requires_rev·mutually_exclusive(양방향)·follows 를 따라간다. see_also 는 아니다.
-- 경로에 이미 있는 키는 다시 넣지 않는다(순환), 깊이 6, 200행. 키마다 가장 얕은 한 행.
CREATE OR REPLACE MACRO docs.rel_walk(wanted, backward) AS TABLE
WITH RECURSIVE e AS (
    SELECT source, path, kind, CASE WHEN backward THEN to_key ELSE from_key END AS a,
           CASE WHEN backward THEN from_key ELSE to_key END AS b, cond, rev_min, status, confidence, section_id, page, quote
    FROM docs.edges WHERE kind IN ('gated_by', 'requires_rev', 'mutually_exclusive', 'follows')
    UNION ALL
    SELECT source, path, kind, to_key, from_key, cond, rev_min, status, confidence, section_id, page, quote
    FROM docs.edges WHERE kind = 'mutually_exclusive'
), walk AS (
    SELECT source, path, key, 0 AS depth, [key] AS trail, NULL::VARCHAR AS kind, NULL::VARCHAR AS via,
           NULL::VARCHAR AS cond, NULL::VARCHAR AS rev_min, NULL::VARCHAR AS status, NULL::DOUBLE AS confidence,
           NULL::BIGINT AS section_id, NULL::INTEGER AS page, NULL::VARCHAR AS quote
    FROM docs.rel_keys(wanted)
    UNION ALL
    SELECT w.source, w.path, e.b, w.depth + 1, list_append(w.trail, e.b), e.kind, w.key, e.cond, e.rev_min,
           e.status, e.confidence, e.section_id, e.page, e.quote
    FROM walk w JOIN e ON e.source = w.source AND e.path = w.path AND e.a = w.key
    WHERE w.depth < 6 AND NOT list_contains(w.trail, e.b)
), firsts AS (
    SELECT * FROM walk WHERE depth > 0
    QUALIFY row_number() OVER (PARTITION BY source, path, key ORDER BY depth, kind) = 1
       AND key NOT IN (SELECT key FROM docs.rel_keys(wanted))
)
SELECT f.path, f.depth, f.key, n.name, f.kind, f.via, f.cond, f.rev_min, f.status, f.confidence,
       s.number AS section, f.page, f.quote, f.trail, count(*) OVER () > 200 AS truncated
FROM firsts f
LEFT JOIN docs.rel_names() n ON n.source = f.source AND n.path = f.path AND n.key = f.key
LEFT JOIN docs.sections s ON s.source = f.source AND s.path = f.path AND s.section_id = f.section_id
ORDER BY f.path, f.depth, f.key
LIMIT 200;

-- 사용: SELECT * FROM docs.deps('BAR_ENABLE');     이것을 쓰기 전에 참이어야 하는 것 전부
CREATE OR REPLACE MACRO docs.deps(wanted) AS TABLE SELECT * FROM docs.rel_walk(wanted, false);
-- 사용: SELECT * FROM docs.affects('FOO_CAP');     이것을 바꾸면 뜻·유효성이 달라지는 것
CREATE OR REPLACE MACRO docs.affects(wanted) AS TABLE SELECT * FROM docs.rel_walk(wanted, true);

-- 사용: SELECT * FROM docs.proc('FOO Entry');      절차의 단계 순서대로
CREATE OR REPLACE MACRO docs.proc(wanted) AS TABLE
SELECT p.path, p.proc_key, p.name AS procedure, t.step_no, t.label, t.actor, t.action,
       coalesce(printf('%05Xh', r.addr_lo) || CASE WHEN f.field_key IS NULL THEN '' ELSE
                '[' || CASE WHEN f.bit_hi = f.bit_lo THEN f.bit_hi::VARCHAR ELSE f.bit_hi || ':' || f.bit_lo END || ']' END,
                t.target_text) AS target,
       coalesce(f.name, r.name, t.target_text) AS target_name, t.value_text, t.value, t.timeout_text, t.timeout_us,
       t.cond, t.on_fail, t.status, t.confidence, s.number AS section, t.page, t.text
FROM docs.procs p
JOIN docs.proc_steps t USING (source, path, proc_key)
LEFT JOIN docs.fields f ON f.source = t.source AND f.path = t.path AND f.field_key = t.field_key
LEFT JOIN docs.regs r ON r.source = t.source AND r.path = t.path AND r.reg_key = t.reg_key
LEFT JOIN docs.sections s ON s.source = p.source AND s.path = p.path AND s.section_id = p.section_id
WHERE p.proc_key = trim(wanted) OR contains(lower(p.name), lower(trim(wanted)))
ORDER BY p.path, p.proc_key, t.step_no;

-- 사용: SELECT * FROM docs.proc_chain('FOO Entry');
-- role 'proc': 선행 절차(follows 닫힘, 먼저 할 것부터) / role 'pre': 그 절차들이 쓰는 필드의 선행 조건(gated_by·requires_rev·배타)
CREATE OR REPLACE MACRO docs.proc_chain(wanted) AS TABLE
WITH RECURSIVE chain AS (
    SELECT source, path, proc_key AS key, 0 AS depth, [proc_key] AS trail, NULL::VARCHAR AS quote, NULL::INTEGER AS page
    FROM docs.procs WHERE proc_key = trim(wanted) OR contains(lower(name), lower(trim(wanted)))
    UNION ALL
    SELECT c.source, c.path, e.to_key, c.depth + 1, list_append(c.trail, e.to_key), e.quote, e.page
    FROM chain c JOIN docs.edges e ON e.source = c.source AND e.path = c.path AND e.kind = 'follows'
         AND e.from_kind = 'proc' AND e.from_key = c.key
    WHERE c.depth < 6 AND NOT list_contains(c.trail, e.to_key)
), procs AS (
    SELECT * FROM chain QUALIFY row_number() OVER (PARTITION BY source, path, key ORDER BY depth DESC) = 1
), used AS (
    SELECT DISTINCT t.source, t.path, t.field_key AS key FROM procs p
    JOIN docs.proc_steps t ON t.source = p.source AND t.path = p.path AND t.proc_key = p.key
    WHERE t.field_key IS NOT NULL
), e AS (
    SELECT source, path, kind, from_key AS a, to_key AS b, cond, rev_min, status, confidence, section_id, page, quote
    FROM docs.edges WHERE kind IN ('gated_by', 'requires_rev', 'mutually_exclusive')
    UNION ALL
    SELECT source, path, kind, to_key, from_key, cond, rev_min, status, confidence, section_id, page, quote
    FROM docs.edges WHERE kind = 'mutually_exclusive'
), pre AS (
    SELECT source, path, key, 0 AS depth, [key] AS trail, NULL::VARCHAR AS kind, NULL::VARCHAR AS via, NULL::VARCHAR AS cond,
           NULL::VARCHAR AS status, NULL::VARCHAR AS quote, NULL::INTEGER AS page FROM used
    UNION ALL
    SELECT w.source, w.path, e.b, w.depth + 1, list_append(w.trail, e.b), e.kind, w.key, e.cond, e.status, e.quote, e.page
    FROM pre w JOIN e ON e.source = w.source AND e.path = w.path AND e.a = w.key
    WHERE w.depth < 6 AND NOT list_contains(w.trail, e.b)
)
SELECT p.path, 'proc' AS role, p.depth AS rank, p.key, d.name, NULL AS kind, NULL AS via, NULL AS cond,
       d.status, s.number AS section, coalesce(p.page, d.page_from) AS page, p.quote
FROM procs p JOIN docs.procs d ON d.source = p.source AND d.path = p.path AND d.proc_key = p.key
LEFT JOIN docs.sections s ON s.source = d.source AND s.path = d.path AND s.section_id = d.section_id
UNION ALL
SELECT * FROM (
    SELECT w.path, 'pre', w.depth, w.key, n.name, w.kind, w.via, w.cond, w.status, NULL, w.page, w.quote
    FROM pre w LEFT JOIN docs.rel_names() n ON n.source = w.source AND n.path = w.path AND n.key = w.key
    WHERE w.depth > 0
    QUALIFY row_number() OVER (PARTITION BY w.source, w.path, w.key ORDER BY w.depth) = 1)
ORDER BY role DESC, rank DESC, key
LIMIT 200;
