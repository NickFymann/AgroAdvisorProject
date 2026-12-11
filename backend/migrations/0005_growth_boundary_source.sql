-- Migration 0011 removed start_source_url. Leave its cleanup in place for old
-- databases and skip the obsolete ADD when replaying the migration sequence.
SELECT 1;
