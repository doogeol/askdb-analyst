-- 용어·판·충돌을 부르는 매크로 (docs/design-spec-trust.md §4.4, §6). 표는 specversions.build, speclearn.build 가 채운다.

-- 사용: SELECT * FROM docs.spec_term('PSR');   약어나 풀이 말(대소문자 무시)로 찾은 정의 1행씩
CREATE OR REPLACE MACRO docs.spec_term(wanted) AS TABLE
SELECT t.path, t.term, t.expansion, t.definition, s.number AS section, t.page, t.line, t.quote
FROM docs.spec_terms t
LEFT JOIN docs.sections s ON s.source = t.source AND s.path = t.path AND s.section_id = t.section_id
WHERE upper(t.term) = upper(trim(wanted)) OR lower(t.expansion) = lower(trim(wanted))
ORDER BY t.path, t.line;

-- 사용: SELECT * FROM docs.conflicts_of('FOO_ERROR');   그 이름·주소가 든 충돌
CREATE OR REPLACE MACRO docs.conflicts_of(wanted) AS TABLE
SELECT path, kind, key, a_value, b_value, b_path, a_page, b_page, a_quote, b_quote
FROM docs.conflicts WHERE contains(lower(key), lower(trim(wanted)))
   OR contains(lower(a_value), lower(trim(wanted))) OR contains(lower(b_value), lower(trim(wanted)))
ORDER BY source, path, conflict_no;
