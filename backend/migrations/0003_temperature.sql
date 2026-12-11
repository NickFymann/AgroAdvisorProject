CREATE TABLE IF NOT EXISTS temperature_daily (
    source_cell text NOT NULL,
    day date NOT NULL,
    t2m_c double precision,
    is_missing boolean NOT NULL,
    time_standard text NOT NULL CHECK (time_standard IN ('LST', 'UTC')),
    data_version text NOT NULL,
    retrieved_at timestamptz NOT NULL,
    PRIMARY KEY (source_cell, day, time_standard, data_version),
    CHECK (is_missing = (t2m_c IS NULL))
);

CREATE TABLE IF NOT EXISTS temperature_loads (
    source_cell text NOT NULL,
    start_date date NOT NULL,
    end_date date NOT NULL,
    time_standard text NOT NULL CHECK (time_standard IN ('LST', 'UTC')),
    data_version text NOT NULL,
    retrieved_at timestamptz NOT NULL,
    source_url text NOT NULL,
    complete boolean NOT NULL,
    PRIMARY KEY (source_cell, start_date, end_date, time_standard, data_version),
    CHECK (start_date <= end_date)
);

CREATE INDEX IF NOT EXISTS temperature_loads_coverage_idx
    ON temperature_loads (source_cell, time_standard, start_date, end_date)
    WHERE complete;
