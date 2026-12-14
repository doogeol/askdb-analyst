-- 확장 설치 없이 동작하는 BM25 계열 문서 검색. 색인과 질의가 같은 토크나이저를 쓴다.
-- 라틴/숫자는 단어, 한글은 2글자 조각(조사·어미가 붙어도 검색되도록).
CREATE MACRO docs.tokenize(t) AS list_concat(
    regexp_extract_all(lower(t), '[a-z0-9]+'),
    flatten(list_transform(
        regexp_extract_all(t, '[가-힣]+'),
        lambda w: CASE WHEN length(w) < 2 THEN [w]
                       ELSE list_transform(range(1, length(w)), lambda i: substr(w, i, 2)) END))
);

-- 색인 두 표는 model.index_chunks 가 채운다 (전체 빌드와 빠른 동기화가 같은 문장을 쓴다).
CREATE TABLE docs.terms (term VARCHAR, chunk_id BIGINT, tf BIGINT);
CREATE TABLE docs.idf (term VARCHAR, idf DOUBLE);

-- 사용: SELECT * FROM docs.search('환불 정책') LIMIT 5
CREATE MACRO docs.search(query) AS TABLE
SELECT c.source, c.path, c.start_line, c.end_line,
       round(sum(i.idf * t.tf / (t.tf + 1.5)), 3) AS score, c.content
FROM docs.terms t
JOIN (SELECT DISTINCT unnest(docs.tokenize(query)) AS term) wanted USING (term)
JOIN docs.idf i USING (term)
JOIN docs.chunks c USING (chunk_id)
GROUP BY ALL
ORDER BY score DESC;

-- 사용: SELECT * FROM docs.wiki('순매출') LIMIT 5
CREATE MACRO docs.wiki(query) AS TABLE
SELECT p.title, p.kind, p.status, p.stale, s.path, s.score, s.content
FROM docs.search(query) s JOIN agents.wiki_pages p ON s.source = 'wiki' AND s.path = p.path
ORDER BY s.score DESC;
