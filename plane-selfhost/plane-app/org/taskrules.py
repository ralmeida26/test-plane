"""Task rules that need no database: statuses, working-day turnaround, intake titles, and who a
task goes to. Kept apart from tasks.py so they can be unit-tested (tests/test_taskrules.py).
"""

import re
from datetime import timedelta

# status key -> (state name in Plane, Plane state group). Blocked is a second state in "started".
STATUSES = {
    "backlog": ("Backlog", "backlog"),
    "todo": ("To do", "unstarted"),
    "in_progress": ("In progress", "started"),
    "blocked": ("Blocked", "started"),
    "done": ("Done", "completed"),
    "cancelled": ("Cancelled", "cancelled"),
}
STATUS_LABELS = {k: v[0] for k, v in STATUSES.items()}
OPEN_STATUSES = ("backlog", "todo", "in_progress", "blocked")
PRIORITIES = ("urgent", "high", "medium", "low", "none")
ORIGINS = ("person", "intake", "chain", "recurring", "system", "plane")
DEFAULT_OPEN_LIMIT = 10          # warn when an owner would have more open tasks than this
STATE_COLORS = {"backlog": "#A3A3A3", "todo": "#3A3A3A", "in_progress": "#F59E0B", "blocked": "#EF4444",
                "done": "#16A34A", "cancelled": "#9AA4BC"}


def status_key(state_name, state_group):
    """The status of a work item from its Plane state: by group, with Blocked told apart by name."""
    if state_group == "started":
        return "blocked" if (state_name or "").strip().lower() == "blocked" else "in_progress"
    return {"backlog": "backlog", "triage": "backlog", "unstarted": "todo", "completed": "done",
            "cancelled": "cancelled"}.get(state_group, "backlog")


def add_working_days(start, days):
    """`days` working days (Monday to Friday) after `start`. 0 = the same day, moved to Monday when
    it falls on a weekend. Public holidays are not known here."""
    day, left = start, max(0, int(days))
    while day.weekday() >= 5:
        day += timedelta(days=1)
    while left:
        day += timedelta(days=1)
        if day.weekday() < 5:
            left -= 1
    return day


def working_days_between(start, end):
    """How many working days (Monday to Friday) lie after `start`, up to and including `end`.
    A task due on Friday is 1 working day overdue on Monday. 0 when `end` is not after `start`."""
    n, day = 0, start
    while day < end:
        day += timedelta(days=1)
        if day.weekday() < 5:
            n += 1
    return n


def escalation_step(working_days_overdue, escalation_days):
    """The escalation level an overdue ticket should have reached: 0 none, 1 the team lead,
    2 the role above. `escalation_days` of 0 switches escalation off."""
    if not escalation_days or working_days_overdue < escalation_days:
        return 0
    return 2 if working_days_overdue >= 2 * escalation_days else 1


def recurrence_period(recurrence, day):
    """(key, label) of the period a recurring type gets one ticket for: the ISO week or the month."""
    if recurrence == "weekly":
        year, week, _ = day.isocalendar()
        return f"{year}-W{week:02d}", f"week {week}, {year}"
    if recurrence == "monthly":
        return f"{day.year}-{day.month:02d}", day.strftime("%B %Y")
    return None, None


FIELD_KEY = re.compile(r"^[a-z][a-z0-9_]{0,39}$")


def clean_fields(fields):
    """The field list of an intake template: [{key, label, required}], keys unique."""
    if not isinstance(fields, list):
        raise ValueError("fields must be a list")
    out, seen = [], set()
    for f in fields:
        if not isinstance(f, dict):
            raise ValueError("each field must be an object with key and label")
        key, label = str(f.get("key") or "").strip().lower(), str(f.get("label") or "").strip()
        if not FIELD_KEY.match(key):
            raise ValueError(f"field key \"{key}\" must start with a letter and use only a-z, 0-9 and _")
        if key in seen:
            raise ValueError(f"field key \"{key}\" is used twice")
        if not label or len(label) > 80:
            raise ValueError(f"field \"{key}\" needs a label of at most 80 characters")
        seen.add(key)
        out.append({"key": key, "label": label, "required": f.get("required") is True})
    return out


def intake_values(fields, values):
    """The submitted values of an intake, checked against the template's fields."""
    if not isinstance(values, dict):
        raise ValueError("values must be an object")
    out = {}
    for f in fields:
        raw = values.get(f["key"])
        text = "" if raw is None else str(raw).strip()
        if f["required"] and not text:
            raise ValueError(f"{f['label']} is required")
        if len(text) > 2000:
            raise ValueError(f"{f['label']} is longer than 2000 characters")
        out[f["key"]] = text
    return out


def render_title(pattern, values):
    """'Claim {reference}: {customer}' with the submitted values; unknown names are left as typed."""
    title = re.sub(r"\{([a-z][a-z0-9_]*)\}", lambda m: values.get(m.group(1), m.group(0)) or "", pattern or "")
    return re.sub(r"\s+", " ", title).strip(" :-")[:250]


def chain_order(tasks):
    """Tasks of one parent in chain order: each task after the one it follows (previous_issue_id),
    separate chains and loose tasks by creation time."""
    by_id = {t["id"]: t for t in tasks}
    followers = {}
    for t in tasks:
        if t.get("previous_issue_id") in by_id:
            followers.setdefault(t["previous_issue_id"], []).append(t)
    out, seen = [], set()

    def walk(t):
        if t["id"] in seen:
            return
        seen.add(t["id"])
        out.append(t)
        for nxt in sorted(followers.get(t["id"], []), key=lambda x: x["created_at"]):
            walk(nxt)

    for t in sorted(tasks, key=lambda x: x["created_at"]):
        if t.get("previous_issue_id") not in by_id:
            walk(t)
    for t in sorted(tasks, key=lambda x: x["created_at"]):      # anything left (a loop in the links)
        walk(t)
    return out
