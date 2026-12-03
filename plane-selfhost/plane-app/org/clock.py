"""Clock in / clock out with the rules Plane lacks. A shift is a work item in the Attendance
project (identifier ATT): its creation time is the clock in, moving it to Done sets Plane's
completed_at, which is the clock out; the assignee is the person.

  GET  /org/api/clock/me                     my state, today's hours, this week's hours, my last shifts
  POST /org/api/clock/in                     start a shift (refused while one is open)
  POST /org/api/clock/out                    end my open shift
  GET  /org/api/clock/team?department=       who is in now (a manager's people): in, out, on approved leave, not yet in
  GET  /org/api/clock/shifts?person=&from=&to=   shifts of one person (mine, or someone I manage), with fixes
  POST /org/api/clock/shifts/{id}/fix        a manager enters the real end time {end, reason}
  GET  /org/api/clock/gaps?department=       people with no shift for longer than the long-gap setting
  GET  /org/api/clock/hours?from=&to=&department=&person=   hours per person per day, weekly per person and team

A shift open longer than the flag setting (14 hours) is flagged to the person and their manager and
stays open: only a manager's fix (or the person clocking out) ends it. Flagged open shifts are left
out of the hour totals until they are fixed.
"""

import html
from datetime import datetime, timedelta, timezone

import audit
import avail
import orgchart
import plane
import settings
from core import ApiError, as_date, as_text, as_uuid, person_name, project_by_identifier, route

SHIFT_SQL = """
SELECT i.id, i.sequence_id, i.name, i.created_at AS in_at, i.completed_at AS out_at, s."group" AS state_group,
       coalesce((SELECT a.assignee_id FROM issue_assignees a WHERE a.issue_id = i.id AND a.deleted_at IS NULL
                  ORDER BY a.created_at LIMIT 1), i.created_by_id) AS user_id,
       (i.created_at AT TIME ZONE %(tz)s)::date AS day
  FROM issues i JOIN states s ON s.id = i.state_id
 WHERE i.project_id = %(project)s AND i.deleted_at IS NULL AND i.archived_at IS NULL AND NOT i.is_draft"""
PERSON_IS = """ AND coalesce((SELECT a.assignee_id FROM issue_assignees a WHERE a.issue_id = i.id AND a.deleted_at IS NULL
                               ORDER BY a.created_at LIMIT 1), i.created_by_id) = ANY(%(users)s)"""


def board(conn, workspace_id):
    """The Attendance project with its first started and completed state, or None when it is missing."""
    project = project_by_identifier(conn, workspace_id, "ATT")
    if not project:
        return None
    states = conn.execute(
        'SELECT id, name, "group" FROM states WHERE project_id = %s AND deleted_at IS NULL ORDER BY sequence', (project["id"],)).fetchall()
    pick = lambda group: next((s for s in states if s["group"] == group), None)
    return {"project": project, "started": pick("started"), "completed": pick("completed")}


def require_board(ctx):
    b = board(ctx.conn, ctx.ws_id)
    if not b or not b["started"] or not b["completed"]:
        raise ApiError(409, "There is no Attendance project (identifier ATT) with a started and a completed state in this workspace",
                       not_set_up=True)
    return b


class Scope:
    """Whose shifts the caller may see: their own always; a manager's people by visibility scope."""

    def __init__(self, ctx):
        self.ctx = ctx
        self.S = orgchart.structure_of(ctx)
        self.me = orgchart.person_of_user(self.S, ctx.user_id)
        self.perms = self.S.permissions(self.me, ctx.is_admin)
        self.visible = self.S.visible_department_ids(self.me, ctx.is_admin)      # None = everyone
        self.manager = self.visible is None or bool(self.visible)
        self.by_user = {p["user_id"]: p for p in self.S.active.values() if p["user_id"]}

    def department_of(self, person):
        return self.S.roles[person["role_id"]]["department_id"]

    def people(self, department_id=None):
        """Active people with a login whose shifts the caller may see, optionally of one department."""
        out = []
        for p in self.by_user.values():
            dept = self.department_of(p)
            if department_id and dept != department_id:
                continue
            if self.visible is None or dept in self.visible or p["user_id"] == self.ctx.user_id:
                out.append(p)
        return sorted(out, key=lambda p: (self.S.rank(p["role_id"]), p["full_name"].lower()))

    def can_see_user(self, user_id):
        if user_id == self.ctx.user_id or self.visible is None:
            return True
        p = self.by_user.get(user_id)
        return bool(p) and self.department_of(p) in self.visible

    def can_fix(self, user_id):
        """A manager fixes the shifts of their people, not their own (a workspace admin fixes anyone's)."""
        if self.ctx.is_admin:
            return True
        return bool(self.perms["can_fix_shifts"]) and user_id != self.ctx.user_id and self.can_see_user(user_id)

    def departments(self):
        ids = list(self.S.departments) if self.visible is None else list(self.visible)
        return [{"id": d, "name": self.S.departments[d]["name"], "path": self.S.department_path(d)} for d in ids if d in self.S.departments]


def limits(ctx):
    return {"flag_hours": settings.get(ctx.conn, ctx.ws_id, "shift_flag_hours"),
            "fix_days": settings.get(ctx.conn, ctx.ws_id, "shift_fix_days"),
            "long_gap_days": settings.get(ctx.conn, ctx.ws_id, "long_gap_days")}


def now_of(conn):
    return conn.execute("SELECT now() AS n").fetchone()["n"]


def shape(row, now, flag_hours, fixes=None):
    open_ = row["out_at"] is None and row["state_group"] == "started"
    end = row["out_at"] or (now if open_ else None)
    hours = (end - row["in_at"]).total_seconds() / 3600 if end else None
    fix = (fixes or {}).get(row["id"])
    return {"id": row["id"], "key": f"ATT-{row['sequence_id']}", "user_id": row["user_id"], "day": row["day"],
            "in_at": row["in_at"], "out_at": row["out_at"], "open": open_,
            "hours": round(hours, 2) if hours is not None else None,
            "flagged": bool(open_ and hours is not None and hours > flag_hours),
            "fixed": bool(fix), "fix": fix}


def shifts_of(ctx, b, user_ids, start=None, end=None, limit=2000):
    """Shifts of some people that started in [start, end] (dates in the caller's time zone), newest first."""
    sql, args = SHIFT_SQL + PERSON_IS, {"tz": ctx.tz, "project": b["project"]["id"], "users": list(user_ids)}
    if start:
        sql += " AND (i.created_at AT TIME ZONE %(tz)s)::date >= %(start)s"
        args["start"] = start
    if end:
        sql += " AND (i.created_at AT TIME ZONE %(tz)s)::date <= %(end)s"
        args["end"] = end
    rows = ctx.conn.execute(sql + f" ORDER BY i.created_at DESC LIMIT {int(limit)}", args).fetchall()
    fixes = fixes_of(ctx.conn, [r["id"] for r in rows])
    now, flag = now_of(ctx.conn), settings.get(ctx.conn, ctx.ws_id, "shift_flag_hours")
    return [shape(r, now, flag, fixes) for r in rows]


def open_shifts(ctx, b, user_ids):
    sql = SHIFT_SQL + PERSON_IS + """ AND s."group" = 'started' AND i.completed_at IS NULL ORDER BY i.created_at DESC"""
    rows = ctx.conn.execute(sql, {"tz": ctx.tz, "project": b["project"]["id"], "users": list(user_ids)}).fetchall()
    now, flag = now_of(ctx.conn), settings.get(ctx.conn, ctx.ws_id, "shift_flag_hours")
    return [shape(r, now, flag) for r in rows]


def last_times(ctx, b, user_ids):
    """{user_id: (last clock in, last clock out)} over all time, not just the window a list looks back."""
    if not user_ids:
        return {}
    rows = ctx.conn.execute(
        """SELECT u.user_id, max(u.in_at) AS last_in, max(u.out_at) AS last_out
             FROM (""" + SHIFT_SQL + PERSON_IS + """) u GROUP BY u.user_id""",
        {"tz": ctx.tz, "project": b["project"]["id"], "users": list(user_ids)}).fetchall()
    return {r["user_id"]: (r["last_in"], r["last_out"]) for r in rows}


def with_open(ctx, b, user_ids, shifts):
    """`shifts` plus any open shift that started before the list's window (newest first)."""
    have = {s["id"] for s in shifts}
    extra = [s for s in open_shifts(ctx, b, user_ids) if s["id"] not in have]
    return sorted(shifts + extra, key=lambda s: s["in_at"], reverse=True) if extra else shifts


def fixes_of(conn, issue_ids):
    """The latest fix of each shift: {issue_id: {old_end, new_end, reason, fixed_by_name, at, count}}."""
    if not issue_ids:
        return {}
    rows = conn.execute(
        """SELECT issue_id, old_end, new_end, reason, fixed_by_name, created_at AS at,
                  count(*) OVER (PARTITION BY issue_id) AS count,
                  row_number() OVER (PARTITION BY issue_id ORDER BY created_at DESC) AS n
             FROM custom_shift_fix WHERE issue_id = ANY(%s)""", (list(issue_ids),)).fetchall()
    return {r["issue_id"]: {k: r[k] for k in ("old_end", "new_end", "reason", "fixed_by_name", "at", "count")} for r in rows if r["n"] == 1}


def week_start(day):
    return day - timedelta(days=day.weekday())


def countable(shift):
    """Hours of a shift that go into totals: a flagged open shift counts for nothing until it is fixed."""
    return 0.0 if shift["flagged"] or shift["hours"] is None else shift["hours"]


# --------------------------------------------------------------------------- my clock

def my_state(ctx, b):
    lim = limits(ctx)
    mine = with_open(ctx, b, [ctx.user_id], shifts_of(ctx, b, [ctx.user_id], start=ctx.today - timedelta(days=60), limit=200))
    open_ = next((s for s in mine if s["open"]), None)
    last_in, last_out = last_times(ctx, b, [ctx.user_id]).get(ctx.user_id, (None, None))
    closed = [s for s in mine if s["out_at"]]
    monday = week_start(ctx.today)
    sc = Scope(ctx)
    return {
        "ready": True, "project": b["project"], "today": ctx.today, **lim,
        "state": "in" if open_ else ("out" if any(s["day"] == ctx.today for s in mine) else "not_in"),
        "open": open_,
        "other_open": [s for s in mine if s["open"] and s is not open_],
        "hours_today": round(sum(countable(s) for s in mine if s["day"] == ctx.today), 2),
        "hours_week": round(sum(countable(s) for s in mine if s["day"] >= monday), 2), "week_start": monday,
        "last_in": last_in, "last_out": last_out,
        "shifts": mine[:40],
        "department_path": sc.S.department_path(sc.department_of(sc.me)) if sc.me else [],
        "in_chart": sc.me is not None, "is_manager": sc.manager,
        "can_fix_shifts": ctx.is_admin or bool(sc.perms["can_fix_shifts"]),
        "departments": sc.departments() if sc.manager else [],
        "plane_url": f"/{ctx.ws['slug']}/projects/{b['project']['id']}/issues/",
    }


@route("GET", "/clock/me")
def get_me(ctx):
    b = board(ctx.conn, ctx.ws_id)
    if not b or not b["started"] or not b["completed"]:
        return {"ready": False, "state": None, "shifts": []}
    return my_state(ctx, b)


def lock_person(ctx):
    """One clock action per person at a time, so two quick clicks cannot open two shifts."""
    ctx.conn.execute("SELECT pg_advisory_xact_lock(hashtext(%s))", (f"clock:{ctx.user_id}",))


def ensure_member(ctx, b):
    """Clocking in creates a work item, so the person must be a member of the Attendance project."""
    row = ctx.conn.execute(
        "SELECT 1 FROM project_members WHERE project_id = %s AND member_id = %s AND is_active AND deleted_at IS NULL",
        (b["project"]["id"], ctx.user_id)).fetchone()
    if row:
        return
    try:
        plane.as_system(ctx.conn, ctx.ws, "POST", f"/projects/{b['project']['id']}/project-members/",
                        {"member": str(ctx.user_id), "role": 20 if ctx.is_admin else 15})
    except ApiError as exc:
        raise ApiError(409, "You are not a member of the Attendance project yet, and the system user could not add you "
                            f"({exc.message}). Ask a workspace admin to add you to it in Plane.")


def clock_time(ctx, moment):
    return ctx.conn.execute("SELECT to_char(%s AT TIME ZONE %s, 'HH24:MI') AS t", (moment, ctx.tz)).fetchone()["t"]


def clock_day(ctx, moment):
    return ctx.conn.execute("SELECT (%s AT TIME ZONE %s)::date AS d", (moment, ctx.tz)).fetchone()["d"]


@route("POST", "/clock/in", write=True)
def clock_in(ctx):
    b = require_board(ctx)
    lock_person(ctx)
    still = open_shifts(ctx, b, [ctx.user_id])
    if still:
        raise ApiError(409, f"You are already clocked in, since {clock_time(ctx, still[0]['in_at'])} on {still[0]['day'].isoformat()}"
                            + (". That shift has been open too long: ask your manager to enter its real end time" if still[0]["flagged"] else ""),
                       already_in=True, open=still[0])
    ensure_member(ctx, b)
    now = now_of(ctx.conn)
    who = person_name(ctx.user)
    plane.as_user(ctx, "POST", f"/api/workspaces/{ctx.ws['slug']}/projects/{b['project']['id']}/issues/", {
        "name": f"Shift · {who} · {ctx.today.strftime('%a, %d %b %Y')}", "assignee_ids": [str(ctx.user_id)],
        "state_id": str(b["started"]["id"]), "start_date": ctx.today.isoformat(),
        "description_html": f"<p>Clocked in {clock_time(ctx, now)} via /clock.</p>"})
    return my_state(ctx, b)


@route("POST", "/clock/out", write=True)
def clock_out(ctx):
    b = require_board(ctx)
    lock_person(ctx)
    still = open_shifts(ctx, b, [ctx.user_id])
    if not still:
        raise ApiError(409, "You are not clocked in", not_in=True)
    shift, now = still[0], now_of(ctx.conn)
    plane.as_user(ctx, "PATCH", f"/api/workspaces/{ctx.ws['slug']}/projects/{b['project']['id']}/issues/{shift['id']}/", {
        "state_id": str(b["completed"]["id"]), "target_date": max(ctx.today, shift["day"]).isoformat(),
        "description_html": f"<p>Clocked in {clock_time(ctx, shift['in_at'])}, clocked out {clock_time(ctx, now)} via /clock.</p>"})
    return my_state(ctx, b)


# --------------------------------------------------------------------------- a manager's views

def department_arg(ctx, sc):
    dept = as_uuid(ctx.query.get("department"), "department")
    if dept and dept not in sc.S.departments:
        raise ApiError(404, "No such department")
    if dept and sc.visible is not None and dept not in sc.visible:
        raise ApiError(403, "That department is outside what your role lets you see")
    return dept


@route("GET", "/clock/team")
def who_is_in(ctx):
    """Everyone the caller manages (or one department of them) with what they are doing now."""
    b, sc = require_board(ctx), Scope(ctx)
    dept = department_arg(ctx, sc)
    people = sc.people(dept)
    users = [p["user_id"] for p in people]
    status = avail.for_users(ctx.conn, ctx.ws_id, users, ctx.tz)
    recent = with_open(ctx, b, users, shifts_of(ctx, b, users, start=ctx.today - timedelta(days=45)))
    last = last_times(ctx, b, users)
    fix_from = ctx.today - timedelta(days=limits(ctx)["fix_days"])
    by_user = {}
    for s in recent:
        by_user.setdefault(s["user_id"], []).append(s)
    rows = []
    for p in people:
        st, mine = status[p["user_id"]], by_user.get(p["user_id"], [])
        open_ = next((s for s in mine if s["open"]), None)
        if open_:                                         # per shift: the fix window counts too (not for a workspace admin)
            open_["can_fix"] = sc.can_fix(p["user_id"]) and (ctx.is_admin or open_["day"] >= fix_from)
        state = "in" if open_ else ("on_leave" if st["on_leave"] else ("out" if any(s["day"] == ctx.today for s in mine) else "not_in"))
        rows.append({
            "person_id": p["id"], "user_id": p["user_id"], "name": p["full_name"], "role_name": sc.S.roles[p["role_id"]]["name"],
            "department_id": sc.department_of(p), "department_name": sc.S.departments[sc.department_of(p)]["name"],
            "state": state, "on_leave": st["on_leave"], "since": open_["in_at"] if open_ else None, "open": open_,
            "flagged": bool(open_ and open_["flagged"]),
            "hours_today": round(sum(countable(s) for s in mine if s["day"] == ctx.today), 2),
            "last_in": last.get(p["user_id"], (None, None))[0], "last_out": last.get(p["user_id"], (None, None))[1],
            "can_fix": sc.can_fix(p["user_id"]),
        })
    counts = {k: sum(1 for r in rows if r["state"] == k) for k in ("in", "out", "on_leave", "not_in")}
    return {"today": ctx.today, "department_id": dept, "departments": sc.departments(), "is_manager": sc.manager, **limits(ctx),
            "counts": counts, "people": rows, "flagged": [r for r in rows if r["flagged"]]}


def person_arg(ctx, sc):
    user_id = as_uuid(ctx.query.get("person"), "person") or ctx.user_id
    if not sc.can_see_user(user_id):
        raise ApiError(403, "That person's shifts are outside what your role lets you see")
    return user_id


def date_range(ctx, default_days):
    end = as_date(ctx.query.get("to"), "to") or ctx.today
    start = as_date(ctx.query.get("from"), "from") or end - timedelta(days=default_days - 1)
    if start > end:
        raise ApiError(400, "from cannot be after to")
    if (end - start).days > 400:
        raise ApiError(400, "Choose a range of at most 400 days")
    return start, end


@route("GET", "/clock/shifts")
def list_shifts(ctx):
    b, sc = require_board(ctx), Scope(ctx)
    user_id = person_arg(ctx, sc)
    start, end = date_range(ctx, 30)
    lim = limits(ctx)
    rows = shifts_of(ctx, b, [user_id], start, end)
    earliest = ctx.today - timedelta(days=lim["fix_days"])
    for s in rows:
        s["can_fix"] = sc.can_fix(user_id) and s["day"] >= earliest
    person = sc.by_user.get(user_id)
    return {"user_id": user_id, "name": person["full_name"] if person else None, "from": start, "to": end, **lim, "shifts": rows}


def as_moment(value, field):
    """An ISO date-time with an offset (what a browser's toISOString() gives), as an aware datetime."""
    if not isinstance(value, str) or not value:
        raise ApiError(400, f"{field} is required: a date and time such as 2026-12-03T18:30:00+04:00")
    try:
        moment = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        raise ApiError(400, f"{field} must be a date and time such as 2026-12-03T18:30:00+04:00")
    if moment.tzinfo is None:
        raise ApiError(400, f"{field} needs a time zone offset, such as +04:00 or Z")
    return moment.astimezone(timezone.utc)


@route("POST", "/clock/shifts/{id}/fix", write=True)
def fix_shift(ctx):
    """A manager enters the real end time of a shift (one left open, or one closed at the wrong
    time). The Done state goes through Plane as the manager; Plane's completed_at is then set to
    the real end by SQL, because Plane's API only ever stamps "now"."""
    b, sc = require_board(ctx), Scope(ctx)
    lim = limits(ctx)
    row = ctx.conn.execute(SHIFT_SQL + " AND i.id = %(id)s", {"tz": ctx.tz, "project": b["project"]["id"], "id": ctx.uuid_param()}).fetchone()
    if not row:
        raise ApiError(404, "No such shift")
    if not sc.can_fix(row["user_id"]):
        raise ApiError(403, "Only the person's manager (a role that may fix shifts) or a workspace admin can fix this shift"
                       if row["user_id"] != ctx.user_id else "You cannot fix your own shift; ask your manager")
    now = now_of(ctx.conn)
    if row["day"] < ctx.today - timedelta(days=lim["fix_days"]) and not ctx.is_admin:
        raise ApiError(409, f"A shift can be fixed for {lim['fix_days']} days after it started; this one started on {row['day'].isoformat()}. "
                            "After that only a workspace admin can fix it", too_old=True)
    end = as_moment(ctx.body.get("end"), "end")
    reason = as_text(ctx.body.get("reason"), "reason", required=True, limit=1000)
    if end <= row["in_at"]:
        raise ApiError(400, "The end time must be after the clock in")
    if end > now + timedelta(minutes=1):
        raise ApiError(400, "The end time cannot be in the future")
    later = ctx.conn.execute(
        SHIFT_SQL + PERSON_IS + " AND i.created_at > %(after)s AND i.created_at < %(end)s AND i.id <> %(id)s LIMIT 1",
        {"tz": ctx.tz, "project": b["project"]["id"], "users": [row["user_id"]], "after": row["in_at"], "end": end, "id": row["id"]}).fetchone()
    if later:
        raise ApiError(400, f"That end time is after the person's next clock in ({clock_time(ctx, later['in_at'])} on {later['day'].isoformat()})")
    was_open = row["out_at"] is None
    base = f"/api/workspaces/{ctx.ws['slug']}/projects/{b['project']['id']}/issues/{row['id']}/"
    if row["state_group"] != "completed":
        plane.as_user(ctx, "PATCH", base, {"state_id": str(b["completed"]["id"]), "target_date": clock_day(ctx, end).isoformat()})
    ctx.conn.execute("UPDATE issues SET completed_at = %s WHERE id = %s", (end, row["id"]))
    ctx.conn.execute(
        """INSERT INTO custom_shift_fix (workspace_id, issue_id, person_user_id, old_end, new_end, reason, fixed_by_user_id, fixed_by_name)
           VALUES (%s, %s, %s, %s, %s, %s, %s, %s)""",
        (ctx.ws_id, row["id"], row["user_id"], row["out_at"], end, reason, ctx.user_id, person_name(ctx.user)))
    old_text = "still open" if was_open else f"{clock_time(ctx, row['out_at'])} on {clock_day(ctx, row['out_at']).isoformat()}"
    hours = (end - row["in_at"]).total_seconds() / 3600
    plane.as_user(ctx, "POST", base + "comments/", {"comment_html":
        f"<p><strong>Shift fixed</strong>: clock out set to {clock_time(ctx, end)} ({hours:.1f} h; it was {old_text}). "
        f"Reason: {html.escape(reason)}</p>"})
    who = sc.by_user.get(row["user_id"])
    audit.record(ctx, "shifts", "shift_fixed", "shift", row["id"],
                 f"Fixed {who['full_name'] if who else 'a'} shift ATT-{row['sequence_id']}: clock out {end.isoformat(timespec='minutes')} "
                 f"(was {old_text}). Reason: {reason}",
                 before={"out_at": row["out_at"]}, after={"out_at": end, "reason": reason})
    fresh = ctx.conn.execute(SHIFT_SQL + " AND i.id = %(id)s", {"tz": ctx.tz, "project": b["project"]["id"], "id": row["id"]}).fetchone()
    return {"shift": shape(fresh, now, lim["flag_hours"], fixes_of(ctx.conn, [row["id"]]))}


@route("GET", "/clock/gaps")
def long_gaps(ctx):
    """People the caller manages who have not clocked in for longer than the long-gap setting
    (or never), counted from their start date when they have no shift at all."""
    b, sc = require_board(ctx), Scope(ctx)
    dept = department_arg(ctx, sc)
    lim = limits(ctx)
    people = [p for p in sc.people(dept) if not sc.manager or p["user_id"] != ctx.user_id]     # a manager's people, not the manager
    users = [p["user_id"] for p in people]
    last = {r["user_id"]: r["last_in"] for r in ctx.conn.execute(
        f"""SELECT x.user_id, max(x.in_at) AS last_in FROM ({SHIFT_SQL + PERSON_IS}) x GROUP BY x.user_id""",
        {"tz": ctx.tz, "project": b["project"]["id"], "users": users}).fetchall()} if users else {}
    now, rows = now_of(ctx.conn), []
    for p in people:
        seen = last.get(p["user_id"])
        days = (now - seen).days if seen else (ctx.today - p["start_date"]).days
        if days > lim["long_gap_days"]:
            rows.append({"person_id": p["id"], "user_id": p["user_id"], "name": p["full_name"], "role_name": sc.S.roles[p["role_id"]]["name"],
                         "department_name": sc.S.departments[sc.department_of(p)]["name"], "last_in": seen, "days": days,
                         "never": seen is None, "start_date": p["start_date"]})
    rows.sort(key=lambda r: -r["days"])
    return {"long_gap_days": lim["long_gap_days"], "department_id": dept, "people": rows, "checked": len(people)}


@route("GET", "/clock/hours")
def hours(ctx):
    """Hours per person per day, and per week for each person and for the team. A shift counts on
    the day it started (caller's time zone); a flagged open shift counts for nothing until fixed."""
    b, sc = require_board(ctx), Scope(ctx)
    dept = department_arg(ctx, sc)
    start, end = date_range(ctx, 28)
    one = as_uuid(ctx.query.get("person"), "person")
    if one:
        if not sc.can_see_user(one):
            raise ApiError(403, "That person's hours are outside what your role lets you see")
        people = [p for p in sc.by_user.values() if p["user_id"] == one]
    else:
        people = sc.people(dept)
    if not sc.me and not dept and one in (None, ctx.user_id) and all(p["user_id"] != ctx.user_id for p in people):
        people = [{"id": None, "user_id": ctx.user_id, "full_name": person_name(ctx.user), "role_id": None}] + people   # not in the chart
    users = [p["user_id"] for p in people]
    rows = shifts_of(ctx, b, users, start, end, limit=20000) if users else []
    name_of = {p["user_id"]: p["full_name"] for p in people}
    fix_from = ctx.today - timedelta(days=limits(ctx)["fix_days"])
    per_day, per_week, team_week, needs_fix = {}, {}, {}, []
    for s in rows:
        if s["flagged"]:
            needs_fix.append({**s, "name": name_of.get(s["user_id"]),
                              "can_fix": sc.can_fix(s["user_id"]) and (ctx.is_admin or s["day"] >= fix_from)})
            continue
        h, w = countable(s), week_start(s["day"])
        per_day[(s["user_id"], s["day"])] = per_day.get((s["user_id"], s["day"]), 0) + h
        per_week[(s["user_id"], w)] = per_week.get((s["user_id"], w), 0) + h
        team_week[w] = team_week.get(w, 0) + h
    weeks = sorted({week_start(start + timedelta(days=n)) for n in range((end - start).days + 1)})
    out = []
    for p in people:
        u = p["user_id"]
        days = {d.isoformat(): round(h, 2) for (user, d), h in per_day.items() if user == u}
        in_chart = p["role_id"] is not None
        out.append({"person_id": p["id"], "user_id": u, "name": p["full_name"], "role_name": sc.S.roles[p["role_id"]]["name"] if in_chart else None,
                    "department_name": sc.S.departments[sc.department_of(p)]["name"] if in_chart else None, "days": days,
                    "weeks": {w.isoformat(): round(per_week.get((u, w), 0), 2) for w in weeks},
                    "total": round(sum(days.values()), 2)})
    return {"from": start, "to": end, "department_id": dept, "weeks": weeks, "people": out,
            "team_weeks": {w.isoformat(): round(team_week.get(w, 0), 2) for w in weeks},
            "team_total": round(sum(team_week.values()), 2), "needs_fix": needs_fix, "is_manager": sc.manager, **limits(ctx)}


# --------------------------------------------------------------------------- upkeep (called by the scheduler)

def reapply_fixes(conn):
    """Plane stamps completed_at again whenever a work item's state changes to a completed state.
    When that overwrites a fixed clock-out, put the fixed time back (the latest fix of each shift)."""
    return conn.execute(
        """UPDATE issues i SET completed_at = f.new_end
             FROM (SELECT DISTINCT ON (issue_id) issue_id, new_end FROM custom_shift_fix ORDER BY issue_id, created_at DESC) f,
                  states s
            WHERE i.id = f.issue_id AND s.id = i.state_id AND s."group" = 'completed' AND i.deleted_at IS NULL
              AND i.completed_at IS DISTINCT FROM f.new_end""").rowcount
