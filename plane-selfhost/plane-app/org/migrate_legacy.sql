-- One-off: copy a legacy person-reports-to-person chart (custom_org_chart) into the role map
-- (custom_level, custom_department, custom_role, custom_person). Only needed for a workspace whose
-- chart was edited by hand on the old /org page; a mock company is simply re-seeded.
--
-- Run it once, from plane-selfhost/:
--   docker compose -f plane-app/docker-compose.yaml --env-file plane-app/plane.env exec -T plane-db \
--     sh -c 'PGPASSWORD="$POSTGRES_PASSWORD" psql -v ON_ERROR_STOP=1 -U "$POSTGRES_USER" -d "$POSTGRES_DB"' \
--     < plane-app/org/migrate_legacy.sql
--
-- What it does, per workspace that has legacy rows and no role yet (so running it twice is harmless):
--   * levels      "Level 1", "Level 2", ... one per depth of the old chart (1 = people with no manager)
--   * department  one, named after the workspace, led by the first top role
--   * roles       one per person, named by their old job title (their name when there was none; the
--                 name is added in brackets when two people had the same title), reporting to the
--                 role of their old manager
--   * people      one per legacy row, linked to the same login, holding their role
-- Afterwards HR tidies up on the Structure tab of /org: rename the levels, split the department,
-- and move people who share a job into one role. The legacy table is left as it was.

DO $$
DECLARE
    ws      record;
    n_rows  integer;
    dept_id uuid;
BEGIN
    FOR ws IN
        SELECT w.id, w.name
          FROM workspaces w
         WHERE EXISTS (SELECT 1 FROM custom_org_chart c WHERE c.workspace_id = w.id)
           AND NOT EXISTS (SELECT 1 FROM custom_role r WHERE r.workspace_id = w.id)
    LOOP
        DROP TABLE IF EXISTS _legacy;
        CREATE TEMP TABLE _legacy AS
        WITH RECURSIVE tree AS (
            SELECT c.user_id, c.manager_user_id, c.title, c.created_at, 1 AS depth
              FROM custom_org_chart c
             WHERE c.workspace_id = ws.id
               AND (c.manager_user_id IS NULL
                    OR c.manager_user_id NOT IN (SELECT user_id FROM custom_org_chart WHERE workspace_id = ws.id))
            UNION ALL
            SELECT c.user_id, c.manager_user_id, c.title, c.created_at, t.depth + 1
              FROM custom_org_chart c JOIN tree t ON c.manager_user_id = t.user_id
             WHERE c.workspace_id = ws.id AND t.depth < 50
        )
        SELECT t.user_id, t.manager_user_id, t.depth, t.created_at, gen_random_uuid() AS role_id,
               coalesce(nullif(u.display_name, ''), nullif(trim(u.first_name || ' ' || u.last_name), ''), u.email, 'Unnamed') AS full_name,
               u.email,
               coalesce(nullif(trim(t.title), ''), '') AS title
          FROM tree t JOIN users u ON u.id = t.user_id;

        -- role name: the title, else the person's name; the name in brackets when a title repeats
        ALTER TABLE _legacy ADD COLUMN role_name text;
        UPDATE _legacy l
           SET role_name = CASE
               WHEN l.title = '' THEN l.full_name
               WHEN (SELECT count(*) FROM _legacy x WHERE lower(x.title) = lower(l.title)) > 1 THEN l.title || ' (' || l.full_name || ')'
               ELSE l.title END;
        -- two people with the same name and title would still collide: number them
        UPDATE _legacy l SET role_name = l.role_name || ' #' || d.n
          FROM (SELECT user_id, row_number() OVER (PARTITION BY lower(role_name) ORDER BY created_at) AS n,
                       count(*) OVER (PARTITION BY lower(role_name)) AS total FROM _legacy) d
         WHERE d.user_id = l.user_id AND d.total > 1;

        INSERT INTO custom_level (workspace_id, name, rank)
        SELECT ws.id, 'Level ' || d, d FROM generate_series(1, (SELECT max(depth) FROM _legacy)) AS d
            ON CONFLICT DO NOTHING;

        INSERT INTO custom_department (workspace_id, name) VALUES (ws.id, ws.name) RETURNING id INTO dept_id;

        INSERT INTO custom_role (id, workspace_id, department_id, level_id, name)
        SELECT l.role_id, ws.id, dept_id, lv.id, l.role_name
          FROM _legacy l JOIN custom_level lv ON lv.workspace_id = ws.id AND lv.rank = l.depth AND lv.retired_at IS NULL;
        UPDATE custom_role r SET reports_to_role_id = m.role_id
          FROM _legacy l JOIN _legacy m ON m.user_id = l.manager_user_id
         WHERE r.id = l.role_id;
        UPDATE custom_department SET lead_role_id = (SELECT role_id FROM _legacy WHERE depth = 1 ORDER BY created_at LIMIT 1)
         WHERE id = dept_id;

        WITH added AS (
            INSERT INTO custom_person (workspace_id, user_id, full_name, email, role_id, start_date)
            SELECT ws.id, l.user_id, l.full_name, l.email, l.role_id, l.created_at::date FROM _legacy l
            RETURNING id, role_id, start_date
        )
        INSERT INTO custom_person_history (workspace_id, person_id, kind, role_id, role_name, department_name, effective_date, applied_at)
        SELECT ws.id, a.id, 'join', a.role_id, l.role_name, ws.name, a.start_date, now()
          FROM added a JOIN _legacy l ON l.role_id = a.role_id;

        SELECT count(*) INTO n_rows FROM _legacy;
        INSERT INTO custom_audit (workspace_id, actor_name, area, action, entity_type, summary, after)
        VALUES (ws.id, 'System', 'chart', 'legacy_migrated', 'structure',
                'Copied the old person-to-person chart into the role map: ' || n_rows || ' people, one role each',
                jsonb_build_object('people', n_rows));
        RAISE NOTICE 'workspace %: % people migrated', ws.name, n_rows;
        DROP TABLE _legacy;
    END LOOP;
END $$;
