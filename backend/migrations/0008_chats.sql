CREATE TABLE IF NOT EXISTS chats (
    id uuid PRIMARY KEY,
    owner_id uuid NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    adk_session_id text NOT NULL UNIQUE,
    current_lat double precision,
    current_lon double precision,
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now(),
    CHECK ((current_lat IS NULL) = (current_lon IS NULL)),
    CHECK (current_lat BETWEEN -90 AND 90),
    CHECK (current_lon BETWEEN -180 AND 180)
);

CREATE INDEX IF NOT EXISTS chats_owner_updated_idx
    ON chats (owner_id, updated_at DESC);

CREATE TABLE IF NOT EXISTS chat_runs (
    id uuid PRIMARY KEY,
    chat_id uuid NOT NULL REFERENCES chats(id) ON DELETE CASCADE,
    question text NOT NULL CHECK (length(trim(question)) > 0),
    original_lat double precision NOT NULL CHECK (original_lat BETWEEN -90 AND 90),
    original_lon double precision NOT NULL CHECK (original_lon BETWEEN -180 AND 180),
    status text NOT NULL CHECK (status IN ('pending', 'running', 'completed', 'failed', 'cancelled')),
    result_snapshot jsonb,
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now(),
    finished_at timestamptz,
    CHECK (status <> 'completed' OR result_snapshot IS NOT NULL)
);

CREATE INDEX IF NOT EXISTS chat_runs_chat_created_idx
    ON chat_runs (chat_id, created_at DESC);
