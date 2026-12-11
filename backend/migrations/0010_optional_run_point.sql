ALTER TABLE chat_runs
    ALTER COLUMN original_lat DROP NOT NULL,
    ALTER COLUMN original_lon DROP NOT NULL;

DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_constraint
        WHERE conrelid = 'chat_runs'::regclass
          AND conname = 'chat_runs_original_point_pair'
    ) THEN
        ALTER TABLE chat_runs ADD CONSTRAINT chat_runs_original_point_pair
            CHECK ((original_lat IS NULL) = (original_lon IS NULL));
    END IF;
END $$;
