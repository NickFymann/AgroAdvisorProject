-- Keep inferred yields distinct from directly published crop yields.
ALTER TABLE crop_economic_baselines
    ADD COLUMN IF NOT EXISTS yield_estimated boolean NOT NULL DEFAULT false;
