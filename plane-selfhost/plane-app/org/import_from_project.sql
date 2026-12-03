-- One-off: copy the reporting lines that used to live in the "Org Chart" project (identifier ORG)
-- into custom_org_chart. Each person work item -> one row; its parent's assignee -> manager.
INSERT INTO custom_org_chart (workspace_id, user_id, manager_user_id, role)
SELECT p.workspace_id, ia.assignee_id, ma.assignee_id,
       CASE l.name WHEN 'Executive' THEN 'executive' WHEN 'Manager' THEN 'manager' ELSE 'individual_contributor' END
FROM issues i
JOIN projects p ON p.id = i.project_id AND p.identifier = 'ORG'
JOIN issue_assignees ia ON ia.issue_id = i.id AND ia.deleted_at IS NULL
LEFT JOIN issues m ON m.id = i.parent_id
LEFT JOIN issue_assignees ma ON ma.issue_id = m.id AND ma.deleted_at IS NULL
LEFT JOIN issue_labels il ON il.issue_id = i.id AND il.deleted_at IS NULL
LEFT JOIN labels l ON l.id = il.label_id
WHERE i.deleted_at IS NULL
ON CONFLICT (workspace_id, user_id) DO NOTHING;
