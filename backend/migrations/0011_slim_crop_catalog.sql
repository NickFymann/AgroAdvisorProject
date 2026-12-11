-- Keep the existing catalogue release keys and vectors. Removing their
-- bibliographic attributes does not change the text used for embeddings.
ALTER TABLE crop_search_chunks
    DROP COLUMN IF EXISTS source_url,
    DROP COLUMN IF EXISTS text_version;

ALTER TABLE crop_profiles DROP COLUMN IF EXISTS source_url;

UPDATE crop_profiles AS profile
SET criteria = (
    SELECT jsonb_agg(criterion - 'version' - 'source_url' ORDER BY position)
    FROM jsonb_array_elements(profile.criteria) WITH ORDINALITY AS entry(criterion, position)
)
WHERE EXISTS (
    SELECT FROM jsonb_array_elements(profile.criteria) AS entry(criterion)
    WHERE criterion ?| ARRAY['version', 'source_url']
);

ALTER TABLE crop_growth_windows
    DROP COLUMN IF EXISTS source,
    DROP COLUMN IF EXISTS source_url,
    DROP COLUMN IF EXISTS start_source_url;

-- Only an unknown window needs an explanation at runtime.
UPDATE crop_growth_windows SET reason = NULL
WHERE precision <> 'unknown' AND reason IS NOT NULL;

CREATE OR REPLACE FUNCTION crop_catalog_revision(text) RETURNS numeric
LANGUAGE sql IMMUTABLE STRICT PARALLEL SAFE AS $$
    SELECT coalesce(substring(split_part($1, '.', 2) FROM '^[0-9]+$')::numeric, 0)
$$;

DO $$
BEGIN
    IF EXISTS (SELECT FROM pg_constraint WHERE conrelid = 'crop_search_chunks'::regclass
               AND conname = 'crop_search_chunks_crop_id_profile_version_fkey') THEN
        -- Detach embeddings before pruning releases. A chunk keeps its indexed
        -- release, so search can hide outdated vectors until the next index run.
        ALTER TABLE crop_search_chunks DROP CONSTRAINT crop_search_chunks_crop_id_profile_version_fkey;
        WITH latest AS (
            SELECT DISTINCT ON (id) id, version FROM crop_profiles
            ORDER BY id, split_part(version, '.', 1) DESC, crop_catalog_revision(version) DESC, revision DESC
        )
        DELETE FROM crop_profiles p USING latest
        WHERE p.id = latest.id AND p.version <> latest.version;

        ALTER TABLE crop_profiles DROP CONSTRAINT crop_profiles_pkey, ADD PRIMARY KEY (id);
        ALTER TABLE crop_search_chunks ADD CONSTRAINT crop_search_chunks_profile_fk
            FOREIGN KEY (crop_id) REFERENCES crop_profiles(id) ON DELETE CASCADE;
    END IF;

    IF EXISTS (SELECT FROM pg_constraint WHERE conrelid = 'crop_growth_windows'::regclass
               AND conname = 'crop_growth_windows_crop_id_form_territory_zone_version_key') THEN
        WITH latest AS (
            SELECT DISTINCT ON (crop_id, form, territory, zone) revision FROM crop_growth_windows
            ORDER BY crop_id, form, territory, zone, split_part(version, '.', 1) DESC,
                     crop_catalog_revision(version) DESC, revision DESC
        )
        DELETE FROM crop_growth_windows WHERE revision NOT IN (SELECT revision FROM latest);
        ALTER TABLE crop_growth_windows
            DROP CONSTRAINT crop_growth_windows_crop_id_form_territory_zone_version_key,
            ADD CONSTRAINT crop_growth_windows_key UNIQUE NULLS NOT DISTINCT (crop_id, form, territory, zone);
    END IF;
END
$$;

-- Early releases did not specify a form. Once the same territory and zone
-- have a newer calendar for the crop's current form, its old default is obsolete.
CREATE OR REPLACE FUNCTION crop_catalog_prune_old_defaults() RETURNS void
LANGUAGE sql AS $$
    DELETE FROM crop_growth_windows AS old
    USING crop_profiles AS profile, crop_growth_windows AS current_window
    WHERE old.form IS NULL AND profile.id = old.crop_id
      AND current_window.crop_id = old.crop_id AND current_window.form = profile.form
      AND current_window.territory = old.territory AND current_window.zone IS NOT DISTINCT FROM old.zone
      AND (split_part(current_window.version, '.', 1), crop_catalog_revision(current_window.version))
          > (split_part(old.version, '.', 1), crop_catalog_revision(old.version))
$$;
SELECT crop_catalog_prune_old_defaults();
