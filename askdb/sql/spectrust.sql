-- 추출 증인 (docs/design-spec-trust.md §5.2). specquiz.witnesses 가 채운다. agree: high|mid|low|judged|unresolved.
CREATE TABLE IF NOT EXISTS docs.trust_rows (source VARCHAR, path VARCHAR, kind VARCHAR, key VARCHAR, agree VARCHAR,
                                            witnesses VARCHAR, reason VARCHAR);

-- 사용: SELECT * FROM docs.trust('FOO_ENABLE');  이름이나 키에 해당하는 행의 증인 일치도 (high/mid/low/judged/unresolved)
CREATE OR REPLACE MACRO docs.trust(wanted) AS TABLE
SELECT t.source, t.path, t.kind, t.key, t.agree, t.witnesses, t.reason FROM docs.trust_rows t
WHERE contains(upper(t.key), upper(trim(wanted)))
   OR t.key IN (SELECT field_key FROM docs.fields WHERE upper(name) = upper(trim(wanted)))
   OR t.key IN (SELECT reg_key FROM docs.regs WHERE upper(name) = upper(trim(wanted)))
   OR t.key IN (SELECT field_key || '=' || value_text FROM docs.field_values v JOIN docs.fields f USING (source, path, field_key)
                WHERE upper(f.name) = upper(trim(wanted)))
ORDER BY t.path, t.kind, t.key LIMIT 200;
