-- 导视牌换号后的实物板身份、版级拟合/盲验台账与违规治理。
-- 规则来源：换号后认原板；同一版拟合与盲验按实物板分开；出分板退出盲验；
-- 两版并发同板先出分者得；晚到换签揭出串样/盲验重用则责任版暂停领单、原评分签字留档；
-- 沿用原质心与尺度，换未参与拟合且未出分的板复验，达标并重签后恢复领单；每次评分可回读所用板。

-- 换签记录：label 为导视牌当前号（对应观测行 board），original_board 为实物原板稳定身份。
CREATE TABLE label_changes (
    id uuid PRIMARY KEY,
    label text NOT NULL CHECK (char_length(label) BETWEEN 1 AND 64),
    original_board text NOT NULL CHECK (char_length(original_board) BETWEEN 1 AND 64),
    dataset_id uuid REFERENCES datasets(id) ON DELETE CASCADE,
    changed_at timestamptz,
    actor_id uuid REFERENCES users(id),
    note text CHECK (note IS NULL OR char_length(note) BETWEEN 1 AND 600),
    created_at timestamptz NOT NULL DEFAULT now()
);
CREATE UNIQUE INDEX label_changes_natural_uniq
    ON label_changes (label, original_board, COALESCE(dataset_id, '00000000-0000-0000-0000-000000000000'::uuid));
CREATE INDEX label_changes_label_idx ON label_changes (label, created_at DESC, id DESC);
CREATE INDEX label_changes_original_idx ON label_changes (original_board);

-- 验版（一版拟合 + 盲验 + 治理状态）。
CREATE TABLE verification_editions (
    id uuid PRIMARY KEY,
    code text NOT NULL UNIQUE CHECK (char_length(code) BETWEEN 1 AND 64),
    dataset_id uuid NOT NULL REFERENCES datasets(id),
    run_id uuid REFERENCES runs(id),
    created_by uuid NOT NULL REFERENCES users(id),
    parameters jsonb NOT NULL CHECK (jsonb_typeof(parameters) = 'object'),
    status text NOT NULL DEFAULT 'active' CHECK (status IN ('active', 'suspended', 'restored')),
    suspend_reason text,
    open_incident_id uuid,
    suspended_at timestamptz,
    restored_at timestamptz,
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX editions_dataset_idx ON verification_editions (dataset_id, created_at DESC, id DESC);
CREATE INDEX editions_run_idx ON verification_editions (run_id);
CREATE INDEX editions_status_idx ON verification_editions (status);

-- 每版唯一的原始拟合冻结包：质心与尺度持久化，复验只允许沿用、不得重拟合。
CREATE TABLE edition_fits (
    id uuid PRIMARY KEY,
    edition_id uuid NOT NULL UNIQUE REFERENCES verification_editions(id) ON DELETE CASCADE,
    cluster_count integer NOT NULL CHECK (cluster_count BETWEEN 2 AND 6),
    fields jsonb NOT NULL CHECK (jsonb_typeof(fields) = 'array'),
    seed integer NOT NULL,
    scaler_mean jsonb NOT NULL CHECK (jsonb_typeof(scaler_mean) = 'array'),
    scaler_scale jsonb NOT NULL CHECK (jsonb_typeof(scaler_scale) = 'array'),
    centroids_scaled jsonb NOT NULL CHECK (jsonb_typeof(centroids_scaled) = 'array'),
    centroids_original jsonb NOT NULL CHECK (jsonb_typeof(centroids_original) = 'array'),
    profiles jsonb NOT NULL CHECK (jsonb_typeof(profiles) = 'array'),
    cutoff double precision NOT NULL CHECK (cutoff >= 0),
    fit_boards jsonb NOT NULL CHECK (jsonb_typeof(fit_boards) = 'array'),
    fit_labels jsonb NOT NULL CHECK (jsonb_typeof(fit_labels) = 'array'),
    fit_row_ids jsonb NOT NULL CHECK (jsonb_typeof(fit_row_ids) = 'array'),
    created_by uuid NOT NULL REFERENCES users(id),
    created_at timestamptz NOT NULL DEFAULT now()
);

-- 每次板级评分台账：一块实物板全局只允许一条盲验/复验出分记录（先出分者得）。
CREATE TABLE board_scores (
    id uuid PRIMARY KEY,
    edition_id uuid NOT NULL REFERENCES verification_editions(id),
    fit_id uuid NOT NULL REFERENCES edition_fits(id),
    dataset_id uuid NOT NULL REFERENCES datasets(id),
    round text NOT NULL DEFAULT 'blind' CHECK (round IN ('blind', 'recheck')),
    physical_board text NOT NULL CHECK (char_length(physical_board) BETWEEN 1 AND 64),
    board_label text NOT NULL CHECK (char_length(board_label) BETWEEN 1 AND 64),
    board_labels jsonb NOT NULL CHECK (jsonb_typeof(board_labels) = 'array'),
    label_change_id uuid REFERENCES label_changes(id),
    actor_id uuid NOT NULL REFERENCES users(id),
    microzone_count integer NOT NULL CHECK (microzone_count > 0),
    metrics jsonb NOT NULL CHECK (jsonb_typeof(metrics) = 'object'),
    records jsonb NOT NULL CHECK (jsonb_typeof(records) = 'array'),
    created_at timestamptz NOT NULL DEFAULT now()
);
CREATE UNIQUE INDEX board_scores_physical_uniq ON board_scores (physical_board);
CREATE INDEX board_scores_edition_idx ON board_scores (edition_id, created_at, id);
CREATE INDEX board_scores_board_idx ON board_scores (physical_board, created_at);
CREATE INDEX board_scores_label_idx ON board_scores (board_label);
CREATE INDEX board_scores_round_idx ON board_scores (round, created_at DESC);

-- 换签对账揭出的违规事件；原评分与签字不删除，事件与台账长期留档。
CREATE TABLE verification_incidents (
    id uuid PRIMARY KEY,
    kind text NOT NULL CHECK (kind IN ('sample_mixing', 'blind_reuse', 'mapping_conflict')),
    status text NOT NULL DEFAULT 'open' CHECK (status IN ('open', 'resolved')),
    dedupe_key text NOT NULL UNIQUE,
    primary_edition_id uuid REFERENCES verification_editions(id),
    counterpart_edition_id uuid REFERENCES verification_editions(id),
    physical_board text,
    label text,
    evidence jsonb NOT NULL CHECK (jsonb_typeof(evidence) = 'object'),
    detected_at timestamptz NOT NULL DEFAULT now(),
    resolved_at timestamptz,
    resolution_note text,
    created_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX incidents_status_idx ON verification_incidents (status, detected_at DESC, id DESC);
CREATE INDEX incidents_primary_edition_idx ON verification_incidents (primary_edition_id);
CREATE INDEX incidents_counter_edition_idx ON verification_incidents (counterpart_edition_id);

ALTER TABLE verification_editions
    ADD CONSTRAINT editions_open_incident_fk
    FOREIGN KEY (open_incident_id) REFERENCES verification_incidents(id);

-- 复验单：沿用原冻结质心/尺度，在新板上评分；达标后由审核员重签，通过才恢复领单。
CREATE TABLE reverifications (
    id uuid PRIMARY KEY,
    edition_id uuid NOT NULL REFERENCES verification_editions(id),
    fit_id uuid NOT NULL REFERENCES edition_fits(id),
    actor_id uuid NOT NULL REFERENCES users(id),
    board_score_ids jsonb NOT NULL CHECK (jsonb_typeof(board_score_ids) = 'array'),
    physical_boards jsonb NOT NULL CHECK (jsonb_typeof(physical_boards) = 'array'),
    metrics jsonb NOT NULL CHECK (jsonb_typeof(metrics) = 'object'),
    gate jsonb NOT NULL CHECK (jsonb_typeof(gate) = 'object'),
    status text NOT NULL DEFAULT 'awaiting_signature'
        CHECK (status IN ('awaiting_signature', 'approved', 'rejected')),
    signer_id uuid REFERENCES users(id),
    verdict text CHECK (verdict IS NULL OR verdict IN ('approve', 'reject')),
    note text CHECK (note IS NULL OR char_length(note) BETWEEN 8 AND 600),
    signed_at timestamptz,
    created_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX rechecks_edition_idx ON reverifications (edition_id, created_at DESC, id DESC);
