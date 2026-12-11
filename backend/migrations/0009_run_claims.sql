ALTER TABLE chat_runs
    ADD COLUMN IF NOT EXISTS idempotency_key text;

-- Older deployments allowed concurrent pending rows for one chat. Preserve the
-- latest active row and terminalize the others before adding the constraint.
WITH ranked AS (
    SELECT id, row_number() OVER (
        PARTITION BY chat_id ORDER BY created_at DESC, id DESC
    ) AS position
    FROM chat_runs
    WHERE status IN ('pending', 'running')
)
UPDATE chat_runs AS run
SET status = 'failed', updated_at = now(), finished_at = now()
FROM ranked
WHERE run.id = ranked.id AND ranked.position > 1;

CREATE UNIQUE INDEX IF NOT EXISTS chat_runs_chat_idempotency_idx
    ON chat_runs (chat_id, idempotency_key)
    WHERE idempotency_key IS NOT NULL;

CREATE UNIQUE INDEX IF NOT EXISTS chat_runs_one_active_idx
    ON chat_runs (chat_id)
    WHERE status IN ('pending', 'running');
