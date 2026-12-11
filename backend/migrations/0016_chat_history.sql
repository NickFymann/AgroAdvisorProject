ALTER TABLE chats
    ADD COLUMN IF NOT EXISTS history_version integer NOT NULL DEFAULT 0;

ALTER TABLE chat_runs
    ADD COLUMN IF NOT EXISTS history_version integer NOT NULL DEFAULT 0,
    ADD COLUMN IF NOT EXISTS replace_message_id text;

CREATE TABLE IF NOT EXISTS chat_removed_requests (
    chat_id uuid NOT NULL REFERENCES chats(id) ON DELETE CASCADE,
    idempotency_key text NOT NULL,
    PRIMARY KEY (chat_id, idempotency_key)
);
