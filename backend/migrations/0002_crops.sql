CREATE TABLE IF NOT EXISTS crop_profiles (
    id text NOT NULL,
    version text NOT NULL,
    revision bigint GENERATED ALWAYS AS IDENTITY,
    name_ru text NOT NULL,
    scientific_name text NOT NULL,
    source_url text NOT NULL,
    active boolean NOT NULL DEFAULT true,
    criteria jsonb NOT NULL CHECK (jsonb_typeof(criteria) = 'array'),
    imported_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (id, version)
);

CREATE INDEX IF NOT EXISTS crop_profiles_latest_idx
    ON crop_profiles (id, revision DESC);
