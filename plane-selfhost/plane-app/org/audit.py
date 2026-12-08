"""Audit trail: one row in custom_audit per change made through org-api."""

from psycopg.types.json import Jsonb

from core import jsonable, person_name


def record(ctx, area, action, entity_type, entity_id, summary, before=None, after=None):
    """Write one audit row in the caller's transaction, so it is saved only if the change is."""
    actor = ctx.user or {}
    ctx.conn.execute(
        """INSERT INTO custom_audit (workspace_id, actor_user_id, actor_name, area, action, entity_type, entity_id, summary, before, after)
           VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)""",
        (ctx.ws_id, actor.get("id"), person_name(actor) if actor.get("id") else "System", area, action, entity_type,
         entity_id, summary[:1000],
         Jsonb(jsonable(before)) if before is not None else None,
         Jsonb(jsonable(after)) if after is not None else None))


def record_for(conn, workspace_id, actor_user_id, actor_name, area, action, entity_type, entity_id, summary, before=None, after=None):
    """As record(), for a caller who is not ctx.user: on the endpoints that take no sign-in, and
    for the person an invitation belongs to (planelog.py)."""
    conn.execute(
        """INSERT INTO custom_audit (workspace_id, actor_user_id, actor_name, area, action, entity_type, entity_id, summary, before, after)
           VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)""",
        (workspace_id, actor_user_id, actor_name, area, action, entity_type, entity_id, summary[:1000],
         Jsonb(jsonable(before)) if before is not None else None,
         Jsonb(jsonable(after)) if after is not None else None))


def record_system(conn, workspace_id, area, action, entity_type, entity_id, summary, before=None, after=None):
    """As record(), for changes made by the scheduler rather than by a signed-in person."""
    conn.execute(
        """INSERT INTO custom_audit (workspace_id, actor_name, area, action, entity_type, entity_id, summary, before, after)
           VALUES (%s, 'System', %s, %s, %s, %s, %s, %s, %s)""",
        (workspace_id, area, action, entity_type, entity_id, summary[:1000],
         Jsonb(jsonable(before)) if before is not None else None,
         Jsonb(jsonable(after)) if after is not None else None))


def rows(conn, workspace_id, area=None, entity_id=None, limit=100, before_at=None):
    sql = ["SELECT id, at, actor_user_id, actor_name, area, action, entity_type, entity_id, summary, before, after",
           "FROM custom_audit WHERE workspace_id = %s"]
    args = [workspace_id]
    if area:
        sql.append("AND area = %s")
        args.append(area)
    if entity_id:
        sql.append("AND entity_id = %s")
        args.append(entity_id)
    if before_at:
        sql.append("AND at < %s")
        args.append(before_at)
    sql.append("ORDER BY at DESC LIMIT %s")
    args.append(max(1, min(int(limit), 500)))
    return conn.execute(" ".join(sql), args).fetchall()
