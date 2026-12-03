"""Today's availability of people, read straight from Plane's tables: clock status from the
Attendance project (ATT), approved leave from Leave and absence (LVE), open tasks from Tasks (TSK).
"""

import settings
from core import project_by_identifier

UNKNOWN = {"clock": None, "clock_since": None, "clock_flagged": None, "on_leave": None, "open_tasks": None}
NOTHING = {"clock": "not_in", "clock_since": None, "clock_flagged": False, "on_leave": False, "open_tasks": 0}
OPEN_ISSUE = "i.deleted_at IS NULL AND i.archived_at IS NULL AND NOT i.is_draft"


def for_users(conn, workspace_id, user_ids, tz="UTC"):
    """{user_id: {clock: in|out|not_in, clock_since, clock_flagged, on_leave, open_tasks}} for today in `tz`."""
    out = {u: dict(NOTHING) for u in user_ids}
    if not user_ids:
        return out
    ids = list(user_ids)
    att = project_by_identifier(conn, workspace_id, "ATT")
    flag_hours = settings.get(conn, workspace_id, "shift_flag_hours")   # a shift open longer than this is flagged
    if att:
        rows = conn.execute(
            f"""SELECT ia.assignee_id AS user_id,
                       max(i.created_at) FILTER (WHERE s."group" = 'started' AND i.completed_at IS NULL) AS open_since,
                       bool_or((i.created_at AT TIME ZONE %s)::date = (now() AT TIME ZONE %s)::date) AS today
                  FROM issues i
                  JOIN states s ON s.id = i.state_id
                  JOIN issue_assignees ia ON ia.issue_id = i.id AND ia.deleted_at IS NULL
                 WHERE i.project_id = %s AND {OPEN_ISSUE} AND ia.assignee_id = ANY(%s)
                   AND (i.created_at > now() - interval '2 days' OR (s."group" = 'started' AND i.completed_at IS NULL))
                 GROUP BY ia.assignee_id""", (tz, tz, att["id"], ids)).fetchall()
        for r in rows:
            entry = out[r["user_id"]]
            if r["open_since"]:
                hours = conn.execute("SELECT extract(epoch FROM now() - %s) / 3600 AS h", (r["open_since"],)).fetchone()["h"]
                entry.update(clock="in", clock_since=r["open_since"], clock_flagged=hours > flag_hours)
            elif r["today"]:
                entry["clock"] = "out"
    lve = project_by_identifier(conn, workspace_id, "LVE")
    if lve:
        rows = conn.execute(
            f"""SELECT DISTINCT i.created_by_id AS user_id
                  FROM issues i JOIN states s ON s.id = i.state_id
                 WHERE i.project_id = %s AND {OPEN_ISSUE} AND s."group" = 'completed' AND i.created_by_id = ANY(%s)
                   AND i.start_date <= (now() AT TIME ZONE %s)::date AND i.target_date >= (now() AT TIME ZONE %s)::date""",
            (lve["id"], ids, tz, tz)).fetchall()
        for r in rows:
            out[r["user_id"]]["on_leave"] = True
    tsk = project_by_identifier(conn, workspace_id, "TSK")
    if tsk:
        rows = conn.execute(
            f"""SELECT ia.assignee_id AS user_id, count(*) AS n
                  FROM issues i
                  JOIN states s ON s.id = i.state_id
                  JOIN issue_assignees ia ON ia.issue_id = i.id AND ia.deleted_at IS NULL
                 WHERE i.project_id = %s AND {OPEN_ISSUE} AND s."group" NOT IN ('completed', 'cancelled')
                   AND ia.assignee_id = ANY(%s)
                 GROUP BY ia.assignee_id""", (tsk["id"], ids)).fetchall()
        for r in rows:
            out[r["user_id"]]["open_tasks"] = r["n"]
    return out
