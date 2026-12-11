CREATE TABLE IF NOT EXISTS crop_search_chunks (
    crop_id text NOT NULL,
    criterion_metric text NOT NULL,
    profile_version text NOT NULL,
    text_version text NOT NULL,
    source_url text NOT NULL,
    content text NOT NULL,
    embedding_model text NOT NULL,
    embedding vector(384) NOT NULL,
    indexed_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (crop_id, criterion_metric),
    FOREIGN KEY (crop_id, profile_version)
        REFERENCES crop_profiles (id, version) ON DELETE CASCADE
);
