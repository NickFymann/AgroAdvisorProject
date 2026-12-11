ALTER TABLE users ADD COLUMN IF NOT EXISTS email text;
ALTER TABLE users DROP CONSTRAINT IF EXISTS users_username_check;
ALTER TABLE users ADD CONSTRAINT users_username_check
    CHECK (length(username) BETWEEN 1 AND 254);

CREATE UNIQUE INDEX IF NOT EXISTS users_email_unique_idx
    ON users (lower(email)) WHERE email IS NOT NULL;

DO $$
DECLARE
    demo_ids text[];
BEGIN
    SELECT array_agg(id::text) INTO demo_ids
    FROM users WHERE username IN ('farmer1', 'farmer2');

    IF demo_ids IS NOT NULL THEN
        IF to_regclass('public.sessions') IS NOT NULL THEN
            EXECUTE 'DELETE FROM sessions WHERE user_id = ANY($1)' USING demo_ids;
        END IF;
        IF to_regclass('public.user_states') IS NOT NULL THEN
            EXECUTE 'DELETE FROM user_states WHERE user_id = ANY($1)' USING demo_ids;
        END IF;
        DELETE FROM users WHERE id::text = ANY(demo_ids);
    END IF;
END $$;
