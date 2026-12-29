-- Frozen SQLite schema generated from the pre-M0.1b metadata.
BEGIN TRANSACTION;
CREATE TABLE group_tags (
    id INTEGER NOT NULL,
    group_id INTEGER NOT NULL,
    tag_id INTEGER NOT NULL,
    created_at DATETIME NOT NULL,
    PRIMARY KEY (id),
    CONSTRAINT ux_group_tags_group_tag UNIQUE (group_id, tag_id),
    FOREIGN KEY(group_id) REFERENCES groups (id) ON DELETE CASCADE,
    FOREIGN KEY(tag_id) REFERENCES tags (id) ON DELETE CASCADE
);
CREATE TABLE groups (
    id INTEGER NOT NULL,
    name VARCHAR(255) NOT NULL,
    description TEXT,
    created_at DATETIME NOT NULL,
    updated_at DATETIME NOT NULL,
    PRIMARY KEY (id)
);
CREATE TABLE jobs (
    id INTEGER NOT NULL,
    tag_id INTEGER NOT NULL,
    name VARCHAR(255) NOT NULL,
    schedule_cron VARCHAR(100) NOT NULL,
    enabled BOOLEAN NOT NULL,
    retention_policy_json TEXT,
    created_at DATETIME NOT NULL,
    updated_at DATETIME NOT NULL,
    PRIMARY KEY (id),
    FOREIGN KEY(tag_id) REFERENCES tags (id) ON DELETE RESTRICT
);
CREATE TABLE maintenance_jobs (
    id INTEGER NOT NULL,
    "key" VARCHAR(100) NOT NULL,
    job_type VARCHAR(50) NOT NULL,
    name VARCHAR(255) NOT NULL,
    schedule_cron VARCHAR(100) NOT NULL,
    enabled BOOLEAN NOT NULL,
    config_json TEXT,
    visible_in_ui BOOLEAN NOT NULL,
    created_at DATETIME NOT NULL,
    updated_at DATETIME NOT NULL,
    PRIMARY KEY (id)
);
CREATE TABLE maintenance_runs (
    id INTEGER NOT NULL,
    maintenance_job_id INTEGER NOT NULL,
    started_at DATETIME NOT NULL,
    finished_at DATETIME,
    status VARCHAR(20) NOT NULL,
    message TEXT,
    result_json TEXT,
    PRIMARY KEY (id),
    FOREIGN KEY(maintenance_job_id) REFERENCES maintenance_jobs (id) ON DELETE CASCADE
);
CREATE TABLE runs (
    id INTEGER NOT NULL,
    job_id INTEGER,
    started_at DATETIME NOT NULL,
    finished_at DATETIME,
    status VARCHAR(20) NOT NULL,
    operation VARCHAR(20) NOT NULL,
    message TEXT,
    logs_text TEXT,
    PRIMARY KEY (id),
    FOREIGN KEY(job_id) REFERENCES jobs (id)
);
CREATE TABLE settings (
    id INTEGER NOT NULL,
    global_retention_policy_json TEXT,
    created_at DATETIME NOT NULL,
    updated_at DATETIME NOT NULL,
    PRIMARY KEY (id)
);
CREATE TABLE tags (
    id INTEGER NOT NULL,
    slug VARCHAR(255) NOT NULL,
    display_name VARCHAR(255) NOT NULL,
    created_at DATETIME NOT NULL,
    updated_at DATETIME NOT NULL,
    PRIMARY KEY (id)
);
CREATE TABLE target_runs (
    id INTEGER NOT NULL,
    run_id INTEGER NOT NULL,
    target_id INTEGER NOT NULL,
    started_at DATETIME NOT NULL,
    finished_at DATETIME,
    status VARCHAR(20) NOT NULL,
    operation VARCHAR(20) NOT NULL,
    message TEXT,
    artifact_path VARCHAR(500),
    artifact_bytes INTEGER,
    sha256 VARCHAR(64),
    source_identity_json TEXT,
    logs_text TEXT,
    PRIMARY KEY (id),
    FOREIGN KEY(run_id) REFERENCES runs (id) ON DELETE CASCADE,
    FOREIGN KEY(target_id) REFERENCES targets (id) ON DELETE CASCADE
);
CREATE TABLE target_tags (
    id INTEGER NOT NULL,
    target_id INTEGER NOT NULL,
    tag_id INTEGER NOT NULL,
    origin VARCHAR(10) NOT NULL,
    source_group_id INTEGER,
    is_auto_tag BOOLEAN NOT NULL,
    created_at DATETIME NOT NULL,
    PRIMARY KEY (id),
    CONSTRAINT ux_target_tags_target_tag_origin UNIQUE (target_id, tag_id, origin),
    CONSTRAINT ck_target_tags_origin CHECK (origin IN ('AUTO','DIRECT','GROUP')),
    FOREIGN KEY(target_id) REFERENCES targets (id) ON DELETE CASCADE,
    FOREIGN KEY(tag_id) REFERENCES tags (id) ON DELETE CASCADE,
    FOREIGN KEY(source_group_id) REFERENCES groups (id) ON DELETE CASCADE
);
CREATE TABLE targets (
    id INTEGER NOT NULL,
    name VARCHAR(255) NOT NULL,
    slug VARCHAR(100) NOT NULL,
    plugin_name VARCHAR(100),
    plugin_config_json TEXT,
    group_id INTEGER,
    created_at DATETIME NOT NULL,
    updated_at DATETIME NOT NULL,
    PRIMARY KEY (id),
    FOREIGN KEY(group_id) REFERENCES groups (id) ON DELETE SET NULL
);
CREATE INDEX ix_groups_id ON groups (id);
CREATE UNIQUE INDEX ix_groups_name ON groups (name);
CREATE INDEX ix_maintenance_jobs_id ON maintenance_jobs (id);
CREATE INDEX ix_maintenance_jobs_enabled ON maintenance_jobs (enabled);
CREATE INDEX ix_maintenance_jobs_job_type ON maintenance_jobs (job_type);
CREATE INDEX ix_maintenance_jobs_visible_in_ui ON maintenance_jobs (visible_in_ui);
CREATE UNIQUE INDEX ix_maintenance_jobs_key ON maintenance_jobs ("key");
CREATE UNIQUE INDEX ix_tags_slug ON tags (slug);
CREATE UNIQUE INDEX ux_tags_slug ON tags (slug);
CREATE INDEX ix_tags_id ON tags (id);
CREATE INDEX ix_jobs_name ON jobs (name);
CREATE INDEX ix_jobs_id ON jobs (id);
CREATE INDEX ix_jobs_tag_id ON jobs (tag_id);
CREATE INDEX ix_maintenance_runs_maintenance_job_id ON maintenance_runs (maintenance_job_id);
CREATE INDEX ix_maintenance_runs_status ON maintenance_runs (status);
CREATE INDEX ix_maintenance_runs_started_at ON maintenance_runs (started_at);
CREATE INDEX ix_maintenance_runs_id ON maintenance_runs (id);
CREATE INDEX ix_group_tags_id ON group_tags (id);
CREATE INDEX ix_group_tags_tag_id ON group_tags (tag_id);
CREATE INDEX ix_group_tags_group_id ON group_tags (group_id);
CREATE INDEX ix_targets_id ON targets (id);
CREATE INDEX ix_targets_group_id ON targets (group_id);
CREATE INDEX idx_targets_group_id ON targets (group_id);
CREATE UNIQUE INDEX ix_targets_name ON targets (name);
CREATE UNIQUE INDEX ix_targets_slug ON targets (slug);
CREATE INDEX ix_targets_plugin_name ON targets (plugin_name);
CREATE INDEX ix_runs_job_id ON runs (job_id);
CREATE INDEX ix_runs_id ON runs (id);
CREATE INDEX ix_runs_status ON runs (status);
CREATE INDEX ix_runs_operation ON runs (operation);
CREATE INDEX ix_target_tags_id ON target_tags (id);
CREATE INDEX idx_target_tags_target ON target_tags (target_id);
CREATE INDEX idx_target_tags_tag ON target_tags (tag_id);
CREATE INDEX ix_target_tags_target_id ON target_tags (target_id);
CREATE INDEX ix_target_tags_tag_id ON target_tags (tag_id);
CREATE INDEX ix_target_runs_operation ON target_runs (operation);
CREATE INDEX ix_target_runs_run_id ON target_runs (run_id);
CREATE INDEX ix_target_runs_id ON target_runs (id);
CREATE INDEX ix_target_runs_status ON target_runs (status);
CREATE INDEX ix_target_runs_target_id ON target_runs (target_id);
COMMIT;
