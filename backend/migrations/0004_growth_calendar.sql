ALTER TABLE crop_profiles
    ADD COLUMN IF NOT EXISTS form text;

CREATE TABLE IF NOT EXISTS crop_growth_windows (
    revision bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    crop_id text NOT NULL,
    form text,
    territory text NOT NULL,
    zone text,
    version text NOT NULL,
    precision text NOT NULL CHECK (precision IN ('month', 'day', 'unknown')),
    end_basis text CHECK (end_basis IN ('maturity', 'harvest')),
    start_month integer,
    start_day integer,
    end_month integer,
    end_day integer,
    source text NOT NULL,
    source_url text,
    reason text,
    imported_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE NULLS NOT DISTINCT (crop_id, form, territory, zone, version)
);

ALTER TABLE crop_growth_windows
    ADD COLUMN IF NOT EXISTS end_basis text CHECK (end_basis IN ('maturity', 'harvest'));

CREATE INDEX IF NOT EXISTS crop_growth_windows_lookup_idx
    ON crop_growth_windows (crop_id, form, territory, zone, version DESC);
