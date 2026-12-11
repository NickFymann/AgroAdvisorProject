CREATE TABLE IF NOT EXISTS calendar_fields (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    owner_id uuid NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    ordinal integer NOT NULL CHECK (ordinal > 0),
    name text NOT NULL CHECK (length(btrim(name)) BETWEEN 1 AND 100),
    lat double precision NOT NULL CHECK (lat BETWEEN -90 AND 90),
    lon double precision NOT NULL CHECK (lon BETWEEN -180 AND 180),
    UNIQUE (owner_id, ordinal)
);

CREATE TABLE IF NOT EXISTS calendar_plantings (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    field_id uuid NOT NULL REFERENCES calendar_fields(id) ON DELETE CASCADE,
    crop_id text NOT NULL,
    crop_name text NOT NULL,
    crop_form text,
    harvest_year smallint NOT NULL CHECK (harvest_year BETWEEN 1 AND 9999),
    planned_sowing_date date,
    sown_date date,
    stage text CHECK (length(btrim(stage)) BETWEEN 1 AND 120),
    finished boolean NOT NULL DEFAULT false,
    created_at timestamptz NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS calendar_plantings_field_idx
    ON calendar_plantings (field_id, created_at, id);

CREATE TABLE IF NOT EXISTS calendar_week_plans (
    planting_id uuid NOT NULL REFERENCES calendar_plantings(id) ON DELETE CASCADE,
    week_start date NOT NULL CHECK (extract(isodow FROM week_start) = 1),
    PRIMARY KEY (planting_id, week_start)
);

CREATE TABLE IF NOT EXISTS calendar_tasks (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    planting_id uuid NOT NULL REFERENCES calendar_plantings(id) ON DELETE CASCADE,
    title text NOT NULL CHECK (length(btrim(title)) BETWEEN 1 AND 200),
    due_date date NOT NULL,
    completed boolean NOT NULL DEFAULT false,
    generated_for_week date,
    FOREIGN KEY (planting_id, generated_for_week)
        REFERENCES calendar_week_plans(planting_id, week_start) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS calendar_tasks_planting_idx
    ON calendar_tasks (planting_id, due_date, id);

CREATE TABLE IF NOT EXISTS calendar_notes (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    planting_id uuid NOT NULL REFERENCES calendar_plantings(id) ON DELETE CASCADE,
    text text NOT NULL CHECK (length(btrim(text)) BETWEEN 1 AND 10000),
    created_at timestamptz NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS calendar_notes_planting_idx
    ON calendar_notes (planting_id, created_at, id);

CREATE TABLE IF NOT EXISTS calendar_messages (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    planting_id uuid NOT NULL REFERENCES calendar_plantings(id) ON DELETE CASCADE,
    sequence bigint GENERATED ALWAYS AS IDENTITY,
    role text NOT NULL CHECK (role IN ('user', 'assistant')),
    text text NOT NULL CHECK (length(btrim(text)) > 0),
    created_at timestamptz NOT NULL DEFAULT statement_timestamp()
);

CREATE INDEX IF NOT EXISTS calendar_messages_planting_idx
    ON calendar_messages (planting_id, sequence);
