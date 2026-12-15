-- 규격서(스펙 PDF)의 절·레지스터를 읽는 매크로 (docs/design-spec-docs.md §2.6, §3.3).
-- 표는 ingest 가 만든다 (specstore.TABLES). 모델 도구는 늘지 않는다: run_sql 로 부른다.

-- '00600h', '600h', '0x600' -> 1536. 그 밖에는 NULL.
CREATE OR REPLACE MACRO docs.hex(t) AS CASE
    WHEN regexp_full_match(lower(trim(t)), '0x[0-9a-f]{1,15}') THEN lower(trim(t))::BIGINT
    WHEN regexp_full_match(lower(trim(t)), '[0-9a-f]{1,15}h') THEN ('0x' || rtrim(lower(trim(t)), 'h'))::BIGINT
    ELSE NULL END;

-- 사용: SELECT * FROM docs.register('00600h');  SELECT * FROM docs.register('SET_POWER');
-- 주소가 행의 범위(addr_lo~addr_hi, 예: 00700h–0070Fh) 안이거나 이름이 같은 표 행 + 표 머리 + 절 + 쪽.
CREATE OR REPLACE MACRO docs.register(wanted) AS TABLE
SELECT r.source, r.path, s.number AS section, s.title AS section_title, r.page,
       t.label AS table_label, t.caption, t.columns, r.cells, r.addr_lo, r.addr_hi, r.name, r.bits, r.line
FROM docs.spec_rows r
JOIN docs.spec_tables t USING (source, path, table_id)
LEFT JOIN docs.sections s ON s.source = r.source AND s.path = r.path AND s.section_id = t.section_id
WHERE (docs.hex(wanted) IS NOT NULL AND r.addr_lo <= docs.hex(wanted) AND docs.hex(wanted) <= r.addr_hi)
   OR upper(r.name) = upper(trim(wanted))
ORDER BY r.source, r.path, r.table_id, r.row_no;

-- 사용: SELECT * FROM docs.section('eDP', '3.5.1.2');
-- path 에 doc_name 이 든 문서의 그 절과 하위 절의 조각을 순서대로, 12,000자까지.
CREATE OR REPLACE MACRO docs.section(doc_name, wanted) AS TABLE
SELECT source, path, section, title, page, kind, start_line, end_line, head, content
FROM (
    SELECT c.source, c.path, s.number AS section, s.title, m.page, m.kind, c.start_line, c.end_line,
           m.head, c.content, c.chunk_id,
           sum(length(c.content)) OVER (ORDER BY c.chunk_id) - length(c.content) AS before
    FROM docs.sections s
    JOIN docs.chunk_meta m ON m.source = s.source AND m.path = s.path AND m.section_id = s.section_id
    JOIN docs.chunks c ON c.chunk_id = m.chunk_id
    WHERE contains(lower(s.path), lower(doc_name))
      AND (s.number = trim(ltrim(trim(wanted), '§')) OR starts_with(s.number, trim(ltrim(trim(wanted), '§')) || '.'))
)
WHERE before < 12000
ORDER BY chunk_id;
