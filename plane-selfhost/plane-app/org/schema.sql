-- Custom table, not part of Plane: the reporting hierarchy per workspace.
-- Read and written by plane-app/org/server.py (the org-api service) for http://localhost/org.
-- Idempotent: safe to run on every start.
CREATE TABLE IF NOT EXISTS custom_org_chart (
    id              uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    workspace_id    uuid NOT NULL REFERENCES workspaces (id) ON DELETE CASCADE,
    user_id         uuid NOT NULL REFERENCES users (id) ON DELETE CASCADE,
    manager_user_id uuid REFERENCES users (id) ON DELETE SET NULL,
    role            text NOT NULL CHECK (role IN ('executive', 'manager', 'individual_contributor')),
    title           text,
    created_at      timestamptz NOT NULL DEFAULT now(),
    updated_at      timestamptz NOT NULL DEFAULT now(),
    CONSTRAINT custom_org_chart_person_unique UNIQUE (workspace_id, user_id),
    CONSTRAINT custom_org_chart_not_self CHECK (manager_user_id IS DISTINCT FROM user_id)
);
CREATE INDEX IF NOT EXISTS custom_org_chart_manager_idx ON custom_org_chart (workspace_id, manager_user_id);
COMMENT ON TABLE custom_org_chart IS 'Custom (not Plane): who reports to whom, per workspace. Served by the org-api sidecar at /org/api/.';
