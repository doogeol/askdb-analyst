-- AGENTS 스키마: 에이전트가 DB 안에서 DB를 배우는 진입점 (DuckDB / 표준 SQL)
CREATE SCHEMA IF NOT EXISTS agents;
CREATE SCHEMA IF NOT EXISTS model;

CREATE TABLE agents.root (
    ord      INTEGER NOT NULL,
    section  VARCHAR NOT NULL,          -- overview | how_to | rule | warning | problem
    content  VARCHAR NOT NULL
);

CREATE TABLE agents.tables (
    table_name  VARCHAR PRIMARY KEY,    -- schema.table
    description VARCHAR,
    grain       VARCHAR,                -- 1행의 의미
    refresh     VARCHAR,                -- 갱신 주기
    row_count   BIGINT,
    source      VARCHAR,
    origin      VARCHAR,                -- 원본 파일
    status      VARCHAR NOT NULL        -- reviewed | draft
);

CREATE TABLE agents.columns (
    table_name     VARCHAR NOT NULL,
    column_name    VARCHAR NOT NULL,
    data_type      VARCHAR NOT NULL,
    description    VARCHAR,
    allowed_values VARCHAR,             -- reviewed 값이 없으면 관측값
    null_ratio     DOUBLE,
    distinct_count BIGINT,
    min_value      VARCHAR,
    max_value      VARCHAR,
    status         VARCHAR NOT NULL,    -- reviewed | draft
    PRIMARY KEY (table_name, column_name)
);

CREATE TABLE agents.joins (
    left_table   VARCHAR NOT NULL,
    left_column  VARCHAR NOT NULL,
    right_table  VARCHAR NOT NULL,
    right_column VARCHAR NOT NULL,
    relationship VARCHAR NOT NULL,      -- many_to_one | one_to_one | ...
    match_ratio  DOUBLE,                -- 왼쪽 값 중 오른쪽에 있는 비율(추정 조인)
    status       VARCHAR NOT NULL       -- reviewed | inferred
);

-- 공식 KPI. 컬럼 하나에 담을 수 없는 계산식이라 별도 테이블로 둔다.
CREATE TABLE agents.metrics (
    name        VARCHAR PRIMARY KEY,
    description VARCHAR,
    sql         VARCHAR NOT NULL,       -- 실행 가능한 SELECT
    status      VARCHAR NOT NULL,       -- reviewed | draft | broken
    error       VARCHAR
);
