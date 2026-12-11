-- Recognize only the report produced by the old advisor. User messages and
-- ordinary assistant replies, including text containing URLs, stay untouched.
CREATE OR REPLACE FUNCTION agronom_legacy_reply(reply text) RETURNS text
LANGUAGE plpgsql IMMUTABLE STRICT AS $$
DECLARE
    summary text;
    number_text text;
BEGIN
    IF reply = 'Числовое сравнение готово. Пояснение модели недоступно; проверьте показатели, причины и источники в карточках.' THEN
        RETURN 'Не удалось подготовить пояснение для этого участка. Попробуйте задать вопрос ещё раз.';
    END IF;
    IF reply !~ '^(Предварительное|Частичное) сравнение для точки [^\n]+\n\s*Культуры:' THEN
        RETURN reply;
    END IF;
    SELECT string_agg(regexp_replace(
        regexp_replace(trim(line), '\s+(Период|Глубина|Окно роста|Основание окна|Полных сезонов|Стандарт времени|Источник[^:]*|Версия наблюдения):.*$', ''),
        '; оптимум [^;]*; допустимый диапазон [^;]*;', ' —'
    ), E'\n' ORDER BY position) INTO summary
    FROM unnest(string_to_array(reply, E'\n')) WITH ORDINALITY AS lines(line, position)
    WHERE position BETWEEN 3 AND 6 AND trim(line) <> '';
    IF summary IS NULL THEN
        RETURN reply;
    END IF;
    FOR number_text IN SELECT DISTINCT m[1] FROM regexp_matches(summary, '(-?[0-9]+[,.][0-9]{3,})', 'g') AS m
    LOOP
        summary := replace(summary, number_text,
            replace(trim_scale(round(replace(number_text, ',', '.')::numeric, 2))::text, '.', ','));
    END LOOP;
    RETURN replace(summary, ' mm', ' мм');
END $$;

CREATE OR REPLACE FUNCTION agronom_compact_snapshot(snapshot jsonb) RETURNS jsonb
LANGUAGE plpgsql IMMUTABLE STRICT AS $$
DECLARE
    result jsonb := snapshot->'result';
    reply text := result->>'answer';
    ids jsonb;
BEGIN
    IF jsonb_typeof(result) IS DISTINCT FROM 'object' THEN
        RETURN snapshot;
    END IF;
    IF jsonb_typeof(result->'assessments') = 'array' THEN
        -- Only named crops in the explanation were actually recommended or
        -- discussed. The historical second line listed every evaluated crop.
        SELECT COALESCE(jsonb_agg(card->'crop_id' ORDER BY ordinal), '[]'::jsonb)
        INTO ids
        FROM jsonb_array_elements(result->'assessments') WITH ORDINALITY AS cards(card, ordinal)
        WHERE strpos(E'\n' || COALESCE(reply, ''), E'\n' || (card->>'name_ru') || ':') > 0;
        result := (result - 'assessments') || jsonb_build_object(
            'kind', 'analysis', 'recommendation_ids', COALESCE(result->'recommendation_ids', ids)
        );
    END IF;
    result := (result - 'snippets') #- '{forecast,source_url}';
    IF reply IS NOT NULL THEN
        result := jsonb_set(result, '{answer}', to_jsonb(agronom_legacy_reply(reply)));
    END IF;
    RETURN jsonb_build_object('result', result);
END $$;

UPDATE chat_runs SET result_snapshot = agronom_compact_snapshot(result_snapshot)
WHERE result_snapshot ?| ARRAY['growth_windows', 'data_versions']
   OR (result_snapshot->'result') ?| ARRAY['assessments', 'snippets']
   OR (result_snapshot#>'{result,forecast}') ? 'source_url';

-- A rolling upgrade, import or restore can still write an older snapshot.
CREATE OR REPLACE FUNCTION agronom_compact_run_write() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
    NEW.result_snapshot := agronom_compact_snapshot(NEW.result_snapshot);
    RETURN NEW;
END $$;

CREATE OR REPLACE TRIGGER compact_chat_run_snapshot
BEFORE INSERT OR UPDATE OF result_snapshot ON chat_runs
FOR EACH ROW WHEN (NEW.result_snapshot IS NOT NULL)
EXECUTE FUNCTION agronom_compact_run_write();

-- ADK creates its tables lazily. Its events table is shared between apps, so
-- limit changes to our advisor's generated events and keep every event ID.
DO $$
BEGIN
    IF EXISTS (
        SELECT 1 FROM pg_attribute WHERE attrelid = to_regclass('events')
        AND attname = 'event_data' AND atttypid = 'jsonb'::regtype AND NOT attisdropped
    ) THEN
        UPDATE events SET event_data = event_data #- '{custom_metadata,data}'
        WHERE app_name = 'agronomic_advisor' AND event_data->>'author' = 'advisor'
          AND event_data#>>'{custom_metadata,kind}' IN ('completed', 'comparison_ready')
          AND (event_data->'custom_metadata') ? 'data'
          AND NOT (event_data ? 'content')
          AND EXISTS (
              SELECT 1 FROM chat_runs r JOIN chats c ON c.id = r.chat_id
              WHERE r.id::text = events.event_data#>>'{custom_metadata,chat_run_id}'
                AND c.adk_session_id = events.session_id AND c.owner_id::text = events.user_id
                AND r.result_snapshot IS NOT NULL
          );

        UPDATE events SET event_data = jsonb_set(event_data, '{content,parts,0,text}',
            to_jsonb(agronom_legacy_reply(event_data#>>'{content,parts,0,text}')))
        WHERE app_name = 'agronomic_advisor' AND event_data->>'author' = 'advisor'
          AND event_data#>>'{content,role}' = 'model'
          AND (event_data#>>'{content,parts,0,text}' LIKE '%сравнение для точки %'
               OR event_data#>>'{content,parts,0,text}' LIKE 'Числовое сравнение готово.%')
          AND event_data#>>'{content,parts,0,text}' <>
              agronom_legacy_reply(event_data#>>'{content,parts,0,text}');
    END IF;
END $$;
