-- One editable baseline per crop and cultivation form. Economic
-- baselines are independent of crop_profiles so a clean database can be seeded
-- before the catalogue import command runs.
CREATE TABLE IF NOT EXISTS crop_economic_baselines (
    crop_id text NOT NULL,
    form text NOT NULL,
    yield_c_ha numeric(12, 2) CHECK (yield_c_ha >= 0),
    yield_period text,
    yield_scope text,
    yield_source_url text,
    yield_source_note text,
    price_rub_t numeric(14, 2) CHECK (price_rub_t >= 0),
    price_period text,
    price_scope text,
    price_source_url text,
    price_source_note text,
    seed_cost_rub_ha numeric(14, 2) CHECK (seed_cost_rub_ha >= 0),
    seed_cost_source_urls text[] NOT NULL DEFAULT '{}',
    fertilizer_cost_rub_ha numeric(14, 2) CHECK (fertilizer_cost_rub_ha >= 0),
    fertilizer_cost_source_urls text[] NOT NULL DEFAULT '{}',
    cost_note text,
    snapshot_version text NOT NULL,
    loaded_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (crop_id, form)
);
