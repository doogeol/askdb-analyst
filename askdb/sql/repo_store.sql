-- The repository store (design repo-analytics §1.2, §3.1): private to the repository job.
-- Times are naive UTC. `branch` is the raw ref name (the key); `name` is its display form.
CREATE TABLE IF NOT EXISTS git_branches (
    branch VARCHAR PRIMARY KEY,
    name VARCHAR,
    head_sha VARCHAR,
    head_at TIMESTAMP,
    head_author VARCHAR,
    is_default BOOLEAN,
    ahead INTEGER,
    behind INTEGER,
    merged BOOLEAN,
    first_seen_at TIMESTAMP,
    changed_at TIMESTAMP,
    rewritten INTEGER,
    files_same INTEGER,
    files_cut BOOLEAN
);

CREATE TABLE IF NOT EXISTS git_commits (
    commit_sha VARCHAR PRIMARY KEY,
    parents VARCHAR[],
    is_merge BOOLEAN,
    is_boundary BOOLEAN,
    author VARCHAR,
    author_id VARCHAR,
    author_domain VARCHAR,
    author_email VARCHAR,
    committer VARCHAR,
    committer_id VARCHAR,
    authored_at TIMESTAMP,
    committed_at TIMESTAMP,
    committed_local TIMESTAMP,
    subject VARCHAR,
    body VARCHAR,
    files_changed INTEGER,
    additions INTEGER,
    deletions INTEGER,
    files_truncated BOOLEAN,
    on_default BOOLEAN
);

CREATE TABLE IF NOT EXISTS git_commit_files (
    commit_sha VARCHAR,
    path VARCHAR,
    old_path VARCHAR,
    change VARCHAR,
    additions INTEGER,
    deletions INTEGER,
    is_binary BOOLEAN,
    folder VARCHAR,
    top_folder VARCHAR,
    ext VARCHAR,
    language VARCHAR,
    PRIMARY KEY (commit_sha, path)
);

CREATE TABLE IF NOT EXISTS git_branch_commits (
    branch VARCHAR,
    commit_sha VARCHAR,
    PRIMARY KEY (branch, commit_sha)
);

CREATE TABLE IF NOT EXISTS git_branch_events (
    branch VARCHAR,
    "at" TIMESTAMP,
    kind VARCHAR,
    old_sha VARCHAR,
    new_sha VARCHAR,
    commits_added INTEGER,
    PRIMARY KEY (branch, "at", kind)
);

-- R2: the tree of every branch head. The default branch is stored in full; another branch stores
-- only the paths whose blob (or mode) differs from the default's, plus one row with blob_sha NULL
-- for each default path it does not have (design §1.2).
CREATE TABLE IF NOT EXISTS git_files (
    branch VARCHAR,
    path VARCHAR,
    blob_sha VARCHAR,
    mode VARCHAR,
    folder VARCHAR,
    top_folder VARCHAR,
    ext VARCHAR,
    PRIMARY KEY (branch, path)
);

-- One row per file content (content addressed, so no source and no branch).
CREATE TABLE IF NOT EXISTS git_blobs (
    blob_sha VARCHAR PRIMARY KEY,
    bytes BIGINT,
    lines BIGINT,
    is_binary BOOLEAN,
    language VARCHAR,
    is_lfs_pointer BOOLEAN
);

CREATE TABLE IF NOT EXISTS meta (
    key VARCHAR PRIMARY KEY,
    value VARCHAR
);
