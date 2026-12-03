#!/usr/bin/env python3
"""Seed a local Plane instance with a mock motor-claims company: a department tree, mock
people, an org chart, approval requests, leave requests, OKRs and a year's worth of mock clock
in/out history, all stored in Plane.

Standard library only. Run from the host:

    python3 -I plane-app/mock/seed.py [--invite you@example.com[:ROLE]] [--workspace-name NAME --workspace-slug SLUG]
                                      [--shifts-only] [--reset-passwords]

What it creates (idempotent: re-running updates rather than duplicates):
  * mock accounts (sign-up through Plane's own auth), credentials in mock-users.json
  * workspace "Northwind Claims" (slug `northwind-claims`, override with --workspace-*), owned by the mock admin
  * project "Departments" (identifier DEPT): one work item per department,
    sub-departments as sub-work-items (parent), people as assignees
  * project "Attendance" (identifier ATT): one work item per shift. Its creation
    time is the clock in, and moving it to Done sets Plane's completed_at, which
    is the clock out. Mock shifts are back-dated through Plane's ORM (the API
    will not accept past timestamps) and tagged with the label "mock-data".
  * table custom_org_chart in Plane's own Postgres (not a project): one row per
    person with their manager, role and job title, written through the org-api service.
  * project "Approvals" (identifier APR): one work item per request; the label is
    the type, the assignee is the approver it is waiting for, decisions are
    comments, and the states are Pending / In review / Approved / Rejected.
  * project "Leave and absence" (identifier LVE): one work item per leave request;
    the label is the leave type, start/due dates are the days off, the assignee
    is the manager it is waiting for, the decision is a comment.
  * project "OKRs" (identifier OKR): objectives and key results as work items
    (level label, owner = assignee, parent = alignment), periods as cycles,
    departments as modules, check-ins as comments.
  * --invite EMAIL[:ROLE] puts an existing Plane account into the workspace and
    every project (default role 20 = Admin) as the Head of Claims: under Maya in
    the org chart, with the Claim handling, Surveying and Workshop network team
    leads reporting to them.
"""

import argparse
import calendar
import http.cookiejar
import json
import os
import random
import secrets
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import date, datetime, timedelta, timezone

HERE = os.path.dirname(os.path.abspath(__file__))
PLANE_APP_DIR = os.path.dirname(HERE)
BASE = os.environ.get("PLANE_URL", "http://localhost").rstrip("/")
# The company: a motor-claims operation. Claim handlers run each claim, surveyors visit twice (first
# to assess the damage and estimate the repair, then to sign off the finished repair), approved
# workshops bid for the repair with quotes, and the Head of Claims awards the best bid.
# --workspace-name / --workspace-slug override these (for example with the real company name).
WORKSPACE = {"name": "Northwind Claims", "slug": "northwind-claims"}
DEPT_PROJECT = {"name": "Departments", "identifier": "DEPT",
                "description": "Org chart. Each work item is a department; sub-work-items are sub-departments; assignees are the people in it."}
ATT_PROJECT = {"name": "Attendance", "identifier": "ATT",
               "description": "Clock in / out. One work item per shift: created = clock in, moved to Done = clock out (completed_at). Written by http://localhost/clock."}
APR_PROJECT = {"name": "Approvals", "identifier": "APR",
               "description": "Approval requests from http://localhost/approvals. Each work item is a request: the label is its type, "
                              "the assignee is whose approval it is waiting for, and every decision is a comment. "
                              "Policy, as levels up the reporting line: Repair award = 2; Supplementary estimate = 2; "
                              "Payout above authority = all; Expense = 1; Purchase = 2; Other = all."}
LEAVE_PROJECT = {"name": "Leave and absence", "identifier": "LVE",
                 "description": "Leave requests from http://localhost/leave. Each work item is one request: the label is the leave type, "
                                "start and due dates are the first and last day off, the assignee is the manager it is waiting for, "
                                "and the decision is a comment. States: Pending / Approved / Rejected. "
                                "Allowance per year, in working days: Annual leave = 22; Sick leave = 10; Unpaid leave = 30; "
                                "Compassionate leave = 5; Training = 5."}
SEED_LABEL = "mock-data"
ROLE_ADMIN, ROLE_MEMBER = 20, 15

# Reporting lines: (person, reports to, role, job title). "you" is the account passed with --invite:
# the Head of Claims, under Maya, with the three claims teams reporting to them. Without --invite
# those teams report straight to Maya.
ORG_CHART = [
    ("maya", None, "Executive", "Managing Director"),
    ("you", "maya", "Manager", "Head of Claims"),
    ("carol", "you", "Manager", "Claims Team Lead"),
    ("bob", "carol", "Individual contributor", "Claim Handler"),
    ("grace", "carol", "Individual contributor", "Claim Handler"),
    ("alice", "you", "Manager", "Chief Surveyor"),
    ("elena", "alice", "Individual contributor", "Motor Surveyor"),
    ("henry", "alice", "Individual contributor", "Motor Surveyor"),
    ("david", "you", "Manager", "Workshop Network Manager"),
    ("farid", "david", "Individual contributor", "Repair Coordinator"),
    ("ines", "maya", "Manager", "Finance & Payouts Manager"),
    ("kwame", "ines", "Individual contributor", "Payments Officer"),
    ("nia", "maya", "Manager", "Customer Care Lead"),
]
YOU_FALLBACK_MANAGER = "maya"  # who "you"'s reports report to when the seed runs without --invite
# Request types: (label, levels of approval up the reporting line, label colour)
APPROVAL_TYPES = [("Repair award", 2, "#2a78d6"), ("Supplementary estimate", 2, "#eda100"),
                  ("Payout above authority", "all", "#d03b3b"), ("Expense", 1, "#1baf7a"),
                  ("Purchase", 2, "#6250d6"), ("Other", "all", "#898781")]
# Plane's default states, renamed per group so the request lifecycle reads naturally in Plane.
APR_STATES = {"backlog": "Draft", "unstarted": "Pending", "started": "In review", "completed": "Approved", "cancelled": "Rejected"}
# requester, type, title, details, decisions in order: (approver, approve|reject, note)
MOCK_REQUESTS = [
    ("farid", "Repair award", "CLM-2041 Toyota Corolla: award to Apex Auto Body",
     "Three quotes received: Apex Auto Body 2,850; Prime Panel Works 3,100; Citywide Motors 3,400. "
     "Surveyor's first estimate 3,000. Recommending Apex: lowest quote, 5-day turnaround, 4.8 rating on the last 20 jobs.",
     [("david", "approve", "Lowest quote and within the surveyor's estimate.")]),
    ("elena", "Supplementary estimate", "CLM-2017 hidden chassis damage, +1,200",
     "Found on teardown at Prime Panel Works. Photos are in the claim file; the workshop cannot continue until this is approved.",
     [("alice", "approve", "Photos confirm it. Please re-inspect before sign-off.")]),
    ("bob", "Payout above authority", "CLM-1988 total loss settlement, 14,500",
     "Pre-accident value agreed with the claimant at 14,500 against a market range of 13,900 to 15,200. Salvage already sold for 2,100.",
     []),
    ("grace", "Repair award", "CLM-2033 Honda Civic: award to Citywide Motors",
     "Only two quotes: Citywide Motors 4,250; Prime Panel Works 4,400. Surveyor's estimate 3,600.",
     [("carol", "reject", "Citywide is 18% above the surveyor's estimate. Re-tender with a third workshop.")]),
    ("henry", "Expense", "Mileage, 412 km of site visits in October",
     "Eleven first surveys and six re-inspections across the region.",
     [("alice", "approve", "")]),
    ("farid", "Purchase", "Three tablets for the surveying team",
     "So surveyors can upload photos and estimates from the workshop instead of at the end of the day.",
     []),
    ("kwame", "Expense", "Courier fees for settlement cheques, 180",
     "September and October courier invoices.",
     [("ines", "approve", "")]),
    ("nia", "Purchase", "Call-centre headsets (6)",
     "Replacing the wired sets; two have failed this month.",
     [("maya", "approve", "Order the standard model.")]),
]
# Leave types: (label, colour). Allowances per year are read from the Leave project's description.
LEAVE_TYPES = [("Annual leave", "#2a78d6"), ("Sick leave", "#d03b3b"), ("Unpaid leave", "#898781"),
               ("Compassionate leave", "#6250d6"), ("Training", "#1baf7a")]
LEAVE_STATES = {"backlog": "Draft", "unstarted": "Pending", "started": "In review", "completed": "Approved", "cancelled": "Rejected"}
# requester, type, first day, last day, note, decision (approver, approve|reject, note) or None (still pending).
# Days are offsets from today (int) or (month, day) in the current year ((month, day, +years) for next year).
MOCK_LEAVE = [
    ("carol", "Annual leave", (12, 21), (12, 23), "Family visit before Christmas.", None),
    ("alice", "Annual leave", 5, 6, "Long weekend.", None),
    ("bob", "Sick leave", -1, 0, "Flu. Working from home is not an option today.", ("carol", "approve", "Get well soon.")),
    ("elena", "Annual leave", 0, 2, "Booked in September.", ("alice", "approve", "")),
    ("farid", "Training", 8, 8, "Workshop network accreditation course.", ("david", "approve", "")),
    ("kwame", "Annual leave", -16, -12, "Holiday.", ("ines", "approve", "")),
    ("henry", "Unpaid leave", (12, 15), (12, 19), "Moving house.", ("alice", "reject", "Elena is off that week too; we cannot have both surveyors out.")),
    ("grace", "Annual leave", (12, 28), (12, 31), "Year end.", ("carol", "approve", "")),
    ("nia", "Annual leave", (12, 24), (1, 2, 1), "Christmas and New Year.", ("maya", "approve", "")),
    ("bob", "Annual leave", -70, -66, "Autumn break.", ("carol", "approve", "")),
    ("grace", "Compassionate leave", -40, -38, "Family bereavement.", ("carol", "approve", "Take the time you need.")),
]
CREDENTIALS_FILE = os.path.join(HERE, "mock-users.json")

# --------------------------------------------------------------------------- mock data

ADMIN = {"key": "maya", "first": "Maya", "last": "Okonkwo", "email": "maya.okonkwo@example.com"}

PEOPLE = [
    ADMIN,
    {"key": "alice", "first": "Alice", "last": "Chen", "email": "alice.chen@example.com"},
    {"key": "bob", "first": "Bob", "last": "Martinez", "email": "bob.martinez@example.com"},
    {"key": "carol", "first": "Carol", "last": "Singh", "email": "carol.singh@example.com"},
    {"key": "david", "first": "David", "last": "Okafor", "email": "david.okafor@example.com"},
    {"key": "elena", "first": "Elena", "last": "Petrova", "email": "elena.petrova@example.com"},
    {"key": "farid", "first": "Farid", "last": "Haddad", "email": "farid.haddad@example.com"},
    {"key": "grace", "first": "Grace", "last": "Kim", "email": "grace.kim@example.com"},
    {"key": "henry", "first": "Henry", "last": "Walsh", "email": "henry.walsh@example.com"},
    {"key": "ines", "first": "Ines", "last": "Moreau", "email": "ines.moreau@example.com"},
    {"key": "kwame", "first": "Kwame", "last": "Mensah", "email": "kwame.mensah@example.com"},
    {"key": "nia", "first": "Nia", "last": "Thompson", "email": "nia.thompson@example.com"},
]

# name, people (keys), children
DEPARTMENTS = [
    ("Claims", ["you"], [  # "you" = the --invite account, Head of Claims
        ("Claim handling", ["carol", "bob", "grace"], []),
        ("Surveying", ["alice", "elena", "henry"], []),
        ("Workshop network", ["david", "farid"], []),
    ]),
    ("Finance & payouts", ["ines", "kwame"], []),
    ("Customer care", ["nia"], []),
    ("Executive office", ["maya"], []),
]

# Clock history profile per person: last = days since the last shift, span = working
# days of history before that, open = the last shift was never clocked out.
CLOCK_PROFILES = {
    "maya": dict(last=0, span=30),
    "alice": dict(last=0, span=60),
    "bob": dict(last=1, span=60),
    "carol": dict(last=0, span=60),
    "david": dict(last=0, span=60),
    "elena": dict(last=730, span=30),             # field surveyor, ~2 years silent  -> flagged
    "farid": dict(last=21, span=60),              # 3 weeks silent                     -> fine
    "grace": None,                                # never clocked                      -> flagged
    "henry": dict(last=400, span=20, open=True),  # clocked in 400 days ago, never out -> flagged
    "ines": dict(last=0, span=60),
    "kwame": dict(last=425, span=30),             # ~14 months silent                  -> flagged
    "nia": dict(last=0, span=45),
}


OKR_PROJECT = {"name": "OKRs", "identifier": "OKR", "cycle_view": True, "module_view": True,
               "description": "Objectives and key results, written by http://localhost/okrs. An objective is a work item "
                              "(label = level, assignee = owner, parent = the objective it aligns to); a key result is its "
                              "sub-work-item labelled 'Key result' with Start/Target/Unit and Current in its description; "
                              "the period is the cycle; the department is the module; check-ins are comments. "
                              "RAG thresholds: On track = 0.7; At risk = 0.4."}
OKR_LEVELS = [("Company", "#d03b3b"), ("Department", "#2a78d6"), ("Individual", "#1baf7a")]
OKR_KR_LABEL = ("Key result", "#eda100")
OKR_STATES = {"backlog": "Draft", "unstarted": "Active", "started": "In progress", "completed": "Closed", "cancelled": "Dropped"}
DEPARTMENT_LEADS = {"Claims": "you", "Finance & payouts": "ines", "Customer care": "nia", "Executive office": "maya"}
# Objectives in order (parents before children). aligned_to: key of the parent objective, or a tuple of
# fallbacks (the first that exists wins). krs: (title, start, target, unit, [(check-in value, note), ...]).
# "current" overrides the Current value of a KR that has no check-ins.
MOCK_OKRS = [
    dict(key="company", owner="maya", set_by="maya", level="Company", period="year", aligned_to=None, department=None,
         title="Settle motor claims faster, fairer and cheaper",
         details="Every claim surveyed quickly, every repair competitively bid, every payout on time.",
         krs=[("Average days from claim to settlement", 21, 12, "days", [(19, "Q1"), (17.5, "Q2"), (15.5, "Q3")]),
              ("Final repair cost vs first surveyor estimate", 108, 100, "%", [(105, ""), (103, "Supplementaries down")]),
              ("Claimant satisfaction after settlement", 3.9, 4.5, "/5", [(4.1, ""), (4.3, "Post-settlement survey launched")])]),
    dict(key="claims-q4", owner="you", set_by="maya", level="Department", period="quarter", aligned_to="company", department="Claims",
         title="Cut the time claims wait on surveys and awards", details="First survey within two days, award within two days of the last quote.",
         krs=[("First survey within 48 hours", 71, 95, "%", []),
              ("Repairs awarded within 2 days of the final quote", 55, 90, "%", [])],
         current={"First survey within 48 hours": 84, "Repairs awarded within 2 days of the final quote": 70}),
    dict(key="fin-q4", owner="ines", set_by="maya", level="Department", period="quarter", aligned_to="company", department="Finance & payouts",
         title="Pay workshops and claimants on time", details="No workshop should chase us for money.",
         krs=[("Payouts within 5 days of approval", 62, 95, "%", [(70, ""), (86, "New payment run on Tuesdays and Fridays")]),
              ("Disputed or duplicate payments per month", 14, 3, "payments", [(11, ""), (6, "")])]),
    dict(key="care-q4", owner="nia", set_by="maya", level="Department", period="quarter", aligned_to="company", department="Customer care",
         title="Keep claimants informed before they call us", details="Proactive updates at every stage of the claim.",
         krs=[("Claims with a status update at every stage", 40, 90, "%", [(55, ""), (76, "SMS updates switched on")]),
              ("Inbound 'where is my claim' calls per month", 620, 300, "calls", [(540, ""), (430, "")])]),
    dict(key="carol-q4", owner="carol", set_by="you", level="Individual", period="quarter", aligned_to=("claims-q4", "company"), department="Claims",
         title="Clear the claim-handling backlog", details="",
         krs=[("Open claims older than 30 days", 48, 10, "claims", [(41, ""), (33, "")])]),
    dict(key="alice-q4", owner="alice", set_by="you", level="Individual", period="quarter", aligned_to=("claims-q4", "company"), department="Claims",
         title="Faster first surveys and sign-offs", details="",
         krs=[("Average hours to first survey", 56, 36, "hours", [(50, ""), (44, "Routes planned by area")]),
              ("Re-inspections within 24 hours of the workshop saying ready", 60, 95, "%", [(72, "")])]),
    dict(key="david-q4", owner="david", set_by="you", level="Individual", period="quarter", aligned_to=("claims-q4", "company"), department="Claims",
         title="Competitive bids on every repair", details="",
         krs=[("Repairs with 3 or more quotes", 42, 90, "%", [(58, ""), (78, "")]),
              ("Average saving against the highest quote", 6, 12, "%", [(8, ""), (10.5, "")])]),
    dict(key="bob-q4", owner="bob", set_by="carol", level="Individual", period="quarter", aligned_to=("carol-q4", "claims-q4", "company"), department="Claims",
         title="Settle total losses faster", details="",
         krs=[("Days to settle a total loss", 30, 18, "days", [(26, ""), (21, "")])]),
    dict(key="grace-q4", owner="grace", set_by="carol", level="Individual", period="quarter", aligned_to=("carol-q4", "claims-q4", "company"), department="Claims",
         title="Fewer claims stuck waiting on documents", details="",
         krs=[("Claims waiting on claimant documents for over 7 days", 35, 10, "claims", [(28, ""), (22, "Reminder texts on day 3")])]),
    dict(key="elena-q4", owner="elena", set_by="alice", level="Individual", period="quarter", aligned_to=("alice-q4", "claims-q4", "company"), department="Claims",
         title="Accurate first estimates", details="",
         krs=[("Supplementary estimates per 100 repairs", 22, 10, "supplementaries", [(18, ""), (15, "")])]),
    dict(key="farid-q4", owner="farid", set_by="david", level="Individual", period="quarter", aligned_to=("david-q4", "claims-q4", "company"), department="Claims",
         title="Grow the approved workshop network", details="",
         krs=[("Approved workshops", 14, 24, "workshops", [(17, ""), (22, "Two new panel shops in the north")])]),
    dict(key="kwame-q4", owner="kwame", set_by="ines", level="Individual", period="quarter", aligned_to="fin-q4", department="Finance & payouts",
         title="Pay every approved repair within a week", details="",
         krs=[("Workshop invoices paid within 5 days", 62, 95, "%", [(75, ""), (88, "")])]),
    dict(key="fin-nov", owner="ines", set_by="ines", level="Department", period="month", aligned_to="fin-q4", department="Finance & payouts",
         title="November payout catch-up", details="Clear the backlog of approved payouts before the December run.",
         krs=[("Approved payouts waiting more than 5 days", 120, 0, "payouts", [(80, ""), (35, "")])]),
]


# --------------------------------------------------------------------------- HTTP client

class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class Session:
    """One Plane browser session: a cookie jar plus the headers Plane expects."""

    def __init__(self, label):
        self.label = label
        self.jar = http.cookiejar.CookieJar()
        self.opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(self.jar), NoRedirect())

    def _open(self, method, path, data=None, headers=None):
        req = urllib.request.Request(BASE + path, data=data, method=method)
        req.add_header("Origin", BASE)
        req.add_header("Referer", BASE + "/")
        for k, v in (headers or {}).items():
            req.add_header(k, v)
        try:
            with self.opener.open(req, timeout=30) as resp:
                return resp.status, resp.headers, resp.read()
        except urllib.error.HTTPError as exc:
            return exc.code, exc.headers, exc.read()

    def cookie(self, name):
        for c in self.jar:
            if c.name == name:
                return c.value
        return None

    def csrf_token(self):
        status, _, body = self._open("GET", "/auth/get-csrf-token/")
        if status != 200:
            raise RuntimeError(f"get-csrf-token failed: {status}")
        return json.loads(body)["csrf_token"]

    def auth_form(self, path, email, password):
        """POST a sign-in/sign-up form. Returns (ok, error_message)."""
        token = self.csrf_token()
        fields = {"email": email, "password": password, "csrfmiddlewaretoken": token}
        data = urllib.parse.urlencode(fields).encode()
        status, headers, _ = self._open("POST", path, data=data, headers={
            "Content-Type": "application/x-www-form-urlencoded",
            "X-CSRFToken": token,
        })
        location = headers.get("Location", "") if headers else ""
        query = urllib.parse.parse_qs(urllib.parse.urlsplit(location).query)
        error = query.get("error_message", [""])[0]
        code = query.get("error_code", [""])[0]
        if self.cookie("session-id") and not error:
            return True, ""
        return False, f"{code} {error}".strip() or f"HTTP {status} -> {location}"

    def json(self, method, path, payload=None, ok=(200, 201)):
        data = json.dumps(payload).encode() if payload is not None else None
        status, _, body = self._open(method, path, data=data, headers={
            "Content-Type": "application/json",
            "Accept": "application/json",
        })
        try:
            parsed = json.loads(body) if body else None
        except ValueError:
            parsed = body.decode("utf-8", "replace")
        if status not in ok:
            raise RuntimeError(f"[{self.label}] {method} {path} -> {status}: {parsed}")
        return parsed


# --------------------------------------------------------------------------- helpers

def log(msg):
    print(msg, flush=True)


def as_list(resp):
    """Some list endpoints return a bare list, others a paginated {"results": [...]}."""
    if isinstance(resp, dict):
        return resp.get("results", [])
    return resp or []


def member_id(entry):
    """Member rows carry either a nested user object or a bare user id."""
    m = entry.get("member")
    return m["id"] if isinstance(m, dict) else m


def compose_exec(service, env, stdin_code, *args):
    """Run a command inside a compose service (used for Plane's Django shell)."""
    cmd = ["docker", "compose", "-f", os.path.join(PLANE_APP_DIR, "docker-compose.yaml"),
           "--env-file", os.path.join(PLANE_APP_DIR, "plane.env"), "exec", "-T"]
    for k, v in env.items():
        cmd += ["-e", f"{k}={v}"]
    cmd += [service, *args]
    result = subprocess.run(cmd, input=stdin_code, capture_output=True, text=True)
    if result.returncode != 0:
        raise RuntimeError(f"{' '.join(args)} failed:\n{result.stdout}{result.stderr}")
    return "\n".join(line for line in result.stdout.splitlines() if "objects imported automatically" not in line).strip()


def django_shell(code, env=None):
    return compose_exec("api", env or {}, code, "python", "manage.py", "shell")


# --------------------------------------------------------------------------- accounts

def load_or_create_credentials():
    """Returns (password, set of emails whose accounts an earlier run already created)."""
    if os.path.exists(CREDENTIALS_FILE):
        with open(CREDENTIALS_FILE, encoding="utf-8") as fh:
            saved = json.load(fh)
        if saved.get("password"):
            known = {a["email"] for a in saved.get("accounts", []) if a.get("user_id")}
            return saved["password"], known
    # One shared password for every mock account: 18 random url-safe chars plus a
    # fixed suffix so it passes Plane's strength check.
    return secrets.token_urlsafe(13) + "-Mock1", set()


def write_credentials(password, people):
    doc = {
        "note": "Mock accounts created by seed.py on this local Plane instance. All share one password.",
        "plane_url": BASE,
        "workspace_url": f"{BASE}/{WORKSPACE['slug']}",
        "password": password,
        "accounts": [
            {"name": f"{p['first']} {p['last']}", "email": p["email"], "user_id": p.get("id"),
             "role": "workspace admin" if p is ADMIN else "member"}
            for p in people
        ],
    }
    with open(CREDENTIALS_FILE, "w", encoding="utf-8") as fh:
        json.dump(doc, fh, indent=2)
    log(f"  credentials written to {CREDENTIALS_FILE}")


_auth_calls = []


def pace_auth():
    """Plane throttles sign-in/sign-up to 10 per minute per IP; stay at 9 per 62 s."""
    now = time.time()
    _auth_calls[:] = [t for t in _auth_calls if now - t < 62]
    if len(_auth_calls) >= 9:
        wait = 62 - (now - _auth_calls[0]) + 1
        log(f"  (pausing {wait:.0f}s for Plane's sign-in rate limit)")
        time.sleep(wait)
    _auth_calls.append(time.time())


def sign_in_or_up(person, password, known):
    """Return an authenticated Session for the person, creating the account if needed.
    `known` says the account was created by an earlier run, so sign-in is tried first."""
    s = Session(person["key"])
    first, second = ("/auth/sign-in/", "/auth/sign-up/") if known else ("/auth/sign-up/", "/auth/sign-in/")
    pace_auth()
    ok, err = s.auth_form(first, person["email"], password)
    if not ok:
        pace_auth()
        ok, err2 = s.auth_form(second, person["email"], password)
        if not ok:
            raise RuntimeError(
                f"could not sign in or sign up as {person['email']} ({err}; {err2}). "
                f"If the account exists with a different password, re-run with --reset-passwords."
            )
        first = second
    log(f"  {'signed in ' if first.endswith('sign-in/') else 'signed up '} {person['email']}")
    me = s.json("GET", "/api/users/me/")
    person["id"] = me["id"]
    # Profile details and onboarding flags, so the web app goes straight to the workspace.
    s.json("PATCH", "/api/users/me/", {
        "first_name": person["first"], "last_name": person["last"],
        "display_name": f"{person['first']} {person['last']}",
    })
    s.json("PATCH", "/api/users/me/onboard/", {"is_onboarded": True})
    s.json("PATCH", "/api/users/me/profile/", {
        "onboarding_step": {"profile_complete": True, "workspace_create": True,
                            "workspace_invite": True, "workspace_join": True},
    })
    return s


def reset_passwords(password, people):
    """Set every mock account's password through Plane's own Django shell (api container)."""
    code = (
        "import os\n"
        "from plane.db.models import User\n"
        "pw = os.environ['MOCK_PASSWORD']\n"
        "emails = os.environ['MOCK_EMAILS'].split(',')\n"
        "for u in User.objects.filter(email__in=emails):\n"
        "    u.set_password(pw); u.is_password_autoset = False; u.save(update_fields=['password', 'is_password_autoset'])\n"
        "    print('  password reset:', u.email)\n"
    )
    out = django_shell(code, {"MOCK_PASSWORD": password, "MOCK_EMAILS": ",".join(p["email"] for p in people)})
    log(out or "  (no matching accounts yet)")


# --------------------------------------------------------------------------- workspace, projects

def ensure_workspace(admin):
    for ws in as_list(admin.json("GET", "/api/users/me/workspaces/")):
        if ws["slug"] == WORKSPACE["slug"]:
            log(f"  workspace exists: {ws['name']} (/{ws['slug']})")
            return ws
    ws = admin.json("POST", "/api/workspaces/", {**WORKSPACE, "organization_size": "2-10"})
    log(f"  workspace created: {ws['name']} (/{ws['slug']})")
    return ws


def invite(admin, slug, invitees):
    """invitees: list of (email, role)."""
    payload = {"emails": [{"email": e, "role": r} for e, r in invitees]}
    try:
        admin.json("POST", f"/api/workspaces/{slug}/invitations/", payload)
        log(f"  invited {len(invitees)} email(s): " + ", ".join(e for e, _ in invitees))
    except RuntimeError as exc:
        # Already-invited / already-member emails come back as 400; that is fine on a re-run.
        if "already member" in str(exc):
            log("  invitations: everyone is already a member, nothing to send")
        else:
            log(f"  invitations: {str(exc)[:300]}")


def ensure_membership(session, slug, email):
    for ws in as_list(session.json("GET", "/api/users/me/workspaces/")):
        if ws["slug"] == slug:
            return True
    # Invitations only auto-join after the emailed token is used; accept it through the API instead.
    for inv in as_list(session.json("GET", "/api/users/me/workspaces/invitations/")):
        if (inv.get("workspace") or {}).get("slug") == slug:
            session.json("POST", "/api/users/me/workspaces/invitations/", {"invitations": [inv["id"]]}, ok=(200, 201, 204))
            log(f"  accepted pending invitation for {email}")
            return True
    return False


def add_existing_member(email, role, slug, project_ids):
    """Put an existing Plane account straight into the workspace (and the projects as admin)
    through Plane's ORM in the api container. Unknown emails stay as invitations."""
    code = (
        "import os\n"
        "from plane.db.models import User, Workspace, WorkspaceMember, WorkspaceMemberInvite, ProjectMember\n"
        "from plane.utils.cache import invalidate_cache_directly\n"
        "email, role, slug = os.environ['M_EMAIL'], int(os.environ['M_ROLE']), os.environ['M_SLUG']\n"
        "project_ids = [p for p in os.environ.get('M_PROJECTS', '').split(',') if p]\n"
        "user = User.objects.filter(email=email).first()\n"
        "ws = Workspace.objects.get(slug=slug)\n"
        "if not user:\n"
        "    print('  no account for', email, '- left as a pending invitation')\n"
        "else:\n"
        "    wm, created = WorkspaceMember.objects.get_or_create(workspace=ws, member=user, defaults={'role': role})\n"
        "    if not created and (wm.role != role or not wm.is_active):\n"
        "        wm.role = role; wm.is_active = True; wm.save()\n"
        "    for pid in project_ids:\n"
        "        ProjectMember.objects.get_or_create(workspace=ws, project_id=pid, member=user, defaults={'role': 20})\n"
        "    WorkspaceMemberInvite.objects.filter(workspace=ws, email=email).delete()\n"
        "    for path in ('/api/workspaces/', '/api/users/me/workspaces/', f'/api/workspaces/{slug}/members/'):\n"
        "        invalidate_cache_directly(path=path, url_params=False, user=False, multiple=True)\n"
        "    print('  workspace member:', email, 'role', role, '(added)' if created else '(already present)')\n"
        "    import json as _j; print('MEMBER_JSON', _j.dumps({'id': str(user.id), 'email': user.email,\n"
        "        'name': user.display_name or (user.first_name + ' ' + user.last_name).strip() or user.email}))\n"
    )
    out = django_shell(code, {"M_EMAIL": email, "M_ROLE": str(role), "M_SLUG": slug, "M_PROJECTS": ",".join(project_ids)})
    member = None
    for line in out.splitlines():
        if line.startswith("MEMBER_JSON "):
            member = json.loads(line[len("MEMBER_JSON "):])
        else:
            log(line)
    return member


def ensure_project(admin, slug, spec, adopt_sample=False):
    projects = as_list(admin.json("GET", f"/api/workspaces/{slug}/projects/"))
    found = next((p for p in projects if p["identifier"] == spec["identifier"]), None)
    if not found and adopt_sample:
        # Plane seeds every new workspace with a sample project named after it ("Departments", DEPAR).
        # Adopt it so the workspace has one Departments project, with the identifier the pages look for.
        found = next((p for p in projects if p["name"].lower() in (spec["name"].lower(), WORKSPACE["name"].lower())), None)
        if found:
            found = admin.json("PATCH", f"/api/workspaces/{slug}/projects/{found['id']}/",
                               {"name": spec["name"], "identifier": spec["identifier"], "description": spec["description"]})
            log(f"  adopted Plane's sample project '{found['name']}' and set its identifier to {found['identifier']}")
            sample = list_issues(admin, slug, found["id"])
            for issue in sample:
                admin.json("DELETE", f"/api/workspaces/{slug}/projects/{found['id']}/issues/{issue['id']}/", ok=(200, 204))
            if sample:
                log(f"  removed {len(sample)} sample work item(s) so only departments remain")
    if found:
        views = {k: spec[k] for k in ("cycle_view", "module_view") if k in spec and found.get(k) != spec[k]}
        if views:
            admin.json("PATCH", f"/api/workspaces/{slug}/projects/{found['id']}/", views, ok=(200, 204))
            log(f"  project {found['identifier']}: enabled {', '.join(views)} in Plane's UI")
        log(f"  project: {found['name']} ({found['identifier']})")
        return found
    p = admin.json("POST", f"/api/workspaces/{slug}/projects/", {**spec, "network": 2})
    log(f"  project created: {p['name']} ({p['identifier']})")
    return p


def ensure_project_members(admin, slug, project_id, people):
    existing = {member_id(m) for m in as_list(admin.json("GET", f"/api/workspaces/{slug}/projects/{project_id}/members/"))}
    new = [{"member_id": p["id"], "role": ROLE_MEMBER} for p in people if p["id"] not in existing]
    if new:
        admin.json("POST", f"/api/workspaces/{slug}/projects/{project_id}/members/", {"members": new})
        log(f"  added {len(new)} project member(s)")


def list_issues(admin, slug, project_id):
    issues, cursor = [], "100:0:0"
    while True:
        page = admin.json("GET", f"/api/workspaces/{slug}/projects/{project_id}/issues/?per_page=100&cursor={cursor}")
        issues.extend(page.get("results", []))
        if not page.get("next_page_results"):
            return issues
        cursor = page["next_cursor"]


# --------------------------------------------------------------------------- labels, states

def ensure_labels(admin, slug, project_id, wanted):
    """wanted: list of (name, color). Returns {name: label_id}."""
    existing = {l["name"]: l["id"] for l in as_list(admin.json("GET", f"/api/workspaces/{slug}/projects/{project_id}/issue-labels/"))}
    for name, color in wanted:
        if name not in existing:
            created = admin.json("POST", f"/api/workspaces/{slug}/projects/{project_id}/issue-labels/", {"name": name, "color": color})
            existing[name] = created["id"]
    return existing


def ensure_states(admin, slug, project_id, names_by_group, default_name):
    """Rename the project's default state in each group and mark one as default. Returns {name: state}."""
    states = as_list(admin.json("GET", f"/api/workspaces/{slug}/projects/{project_id}/states/"))
    by_name = {}
    for group, name in names_by_group.items():
        group_states = sorted([s for s in states if s["group"] == group], key=lambda s: s.get("sequence", 0))
        if not group_states:
            continue
        state = group_states[0]
        if state["name"] != name:
            admin.json("PATCH", f"/api/workspaces/{slug}/projects/{project_id}/states/{state['id']}/", {"name": name}, ok=(200, 204))
            state = {**state, "name": name}
        by_name[name] = state
    default = by_name.get(default_name)
    if default and not default.get("default"):
        admin.json("POST", f"/api/workspaces/{slug}/projects/{project_id}/states/{default['id']}/mark-default/", {}, ok=(200, 204))
    return by_name


# --------------------------------------------------------------------------- org chart

def org_chart_rows(you):
    """ORG_CHART (person, manager, role, title) with the "you" placeholder resolved: present when
    --invite gave an account, else removed and their reports moved to YOU_FALLBACK_MANAGER."""
    rows = []
    for key, manager, role, title in ORG_CHART:
        if key == "you":
            if you:
                rows.append((key, manager, role, title))
            continue
        if manager == "you" and not you:
            manager = YOU_FALLBACK_MANAGER
        rows.append((key, manager, role, title))
    return rows


def manager_of(rows):
    return {row[0]: row[1] for row in rows}


def chain_keys(requester_key, levels, rows):
    """Approvers for a requester: their manager, their manager's manager, ... up to `levels`."""
    manager_of = {row[0]: row[1] for row in rows}
    chain, cur = [], manager_of.get(requester_key)
    while cur and (levels == "all" or len(chain) < levels):
        chain.append(cur)
        cur = manager_of.get(cur)
    return chain


def ensure_org_chart(admin, slug, people, rows):
    """Reporting lines in the custom_org_chart table of Plane's Postgres, written through the
    org-api service (/org/api/), so the same validation applies as on http://localhost/org."""
    try:
        current = admin.json("GET", f"/org/api/chart?workspace={slug}")
    except RuntimeError as exc:
        raise RuntimeError("the org-api service is not reachable (" + str(exc)[:120] + "). Start it with: "
                           "docker compose -f plane-app/docker-compose.yaml --env-file plane-app/plane.env up -d org-api")
    have = {p["user_id"]: p for p in current.get("people", [])}
    role_of = {"Executive": "executive", "Manager": "manager", "Individual contributor": "individual_contributor"}
    written = 0
    for key, manager, role, title in rows:
        person = people[key]
        manager_id = people[manager]["id"] if manager else None
        row = have.get(person["id"])
        if row and row.get("manager_user_id") == manager_id and row.get("role") == role_of[role] and (row.get("title") or None) == title:
            continue
        admin.json("POST", f"/org/api/people?workspace={slug}",
                   {"user_id": person["id"], "manager_user_id": manager_id, "role": role_of[role], "title": title})
        written += 1
    log(f"  org chart table: {written} row(s) written, {len(rows) - written} unchanged")


# --------------------------------------------------------------------------- approval requests

def ensure_requests(sessions, slug, project_id, labels, states, people, rows):
    existing = {i["name"] for i in list_issues(sessions["maya"], slug, project_id)}
    levels_of = {name: levels for name, levels, _ in APPROVAL_TYPES}
    created = 0
    for requester_key, rtype, title, details, decisions in MOCK_REQUESTS:
        name = f"{rtype}: {title}"
        if name in existing:
            continue
        chain = chain_keys(requester_key, levels_of[rtype], rows)
        requester = people[requester_key]
        chain_names = " → ".join(people[k]["name"] for k in chain) or "nobody (auto-approved)"
        payload = {
            "name": name,
            "label_ids": [labels[rtype]],
            "description_html": f"<p>{details}</p><p><em>Requested by {requester['name']}. Approval chain: {chain_names} "
                                f"(policy: {levels_of[rtype]} level(s)).</em></p>",
            "assignee_ids": [people[chain[0]]["id"]] if chain else [],
            "state_id": states["Pending" if chain else "Approved"]["id"],
        }
        issue = sessions[requester_key].json("POST", f"/api/workspaces/{slug}/projects/{project_id}/issues/", payload)
        base = f"/api/workspaces/{slug}/projects/{project_id}/issues/{issue['id']}/"
        for step, (approver_key, decision, note) in enumerate(decisions, start=1):
            approver = sessions[approver_key]
            who = people[approver_key]["name"]
            if decision == "approve":
                approver.json("POST", base + "comments/", {"comment_html": f"<p>✅ Approved by {who} (step {step} of {len(chain)}).{(' ' + note) if note else ''}</p>"})
                if step < len(chain):
                    approver.json("PATCH", base, {"assignee_ids": [people[chain[step]]["id"]], "state_id": states["In review"]["id"]}, ok=(200, 204))
                else:
                    approver.json("PATCH", base, {"state_id": states["Approved"]["id"]}, ok=(200, 204))
            else:
                approver.json("POST", base + "comments/", {"comment_html": f"<p>❌ Rejected by {who} (step {step} of {len(chain)}).{(' ' + note) if note else ''}</p>"})
                approver.json("PATCH", base, {"state_id": states["Rejected"]["id"]}, ok=(200, 204))
        created += 1
    log(f"  requests: {created} created, {len(MOCK_REQUESTS) - created} already present")


# --------------------------------------------------------------------------- leave requests

def leave_day(spec, today):
    """A MOCK_LEAVE day: an int offset from today, or (month, day[, years ahead])."""
    if isinstance(spec, int):
        return today + timedelta(days=spec)
    month, day, *years = spec
    return date(today.year + (years[0] if years else 0), month, day)


def working_days(start, end):
    return sum(1 for i in range((end - start).days + 1) if (start + timedelta(days=i)).weekday() < 5)


def date_range_label(start, end):
    if start == end:
        return start.strftime("%-d %b %Y")
    if (start.year, start.month) == (end.year, end.month):
        return f"{start.day}–{end.strftime('%-d %b %Y')}"
    return f"{start.strftime('%-d %b %Y')} – {end.strftime('%-d %b %Y')}"


def ensure_leave(sessions, slug, project_id, labels, states, people, rows):
    """One work item per leave request: label = type, start/target dates = days off, assignee = the
    requester's manager while pending, decision = comment. Idempotent on the work item's name."""
    existing = {i["name"] for i in list_issues(sessions["maya"], slug, project_id)}
    managers = manager_of(rows)
    today = datetime.now().astimezone().date()
    created = 0
    for requester_key, ltype, start_spec, end_spec, note, decision in MOCK_LEAVE:
        if requester_key not in people:
            continue
        start, end = leave_day(start_spec, today), leave_day(end_spec, today)
        requester = people[requester_key]
        name = f"{ltype}: {date_range_label(start, end)} ({requester['name']})"
        if name in existing:
            continue
        approver_key = managers.get(requester_key)
        approver = people.get(approver_key) if approver_key else None
        days = working_days(start, end)
        payload = {
            "name": name,
            "label_ids": [labels[ltype]],
            "start_date": start.isoformat(), "target_date": end.isoformat(),
            "description_html": f"<p>{note}</p><p><em>Requested by {requester['name']}: {days} working day(s), "
                                f"{date_range_label(start, end)}. Approver: {approver['name'] if approver else 'nobody above them (auto-approved)'}.</em></p>",
            "assignee_ids": [approver["id"]] if approver else [],
            "state_id": states["Pending" if approver else "Approved"]["id"],
        }
        issue = sessions[requester_key].json("POST", f"/api/workspaces/{slug}/projects/{project_id}/issues/", payload)
        base = f"/api/workspaces/{slug}/projects/{project_id}/issues/{issue['id']}/"
        if decision and approver_key in sessions:
            who_key, verdict, dnote = decision
            who = sessions[who_key]
            name_of = people[who_key]["name"]
            if verdict == "approve":
                who.json("POST", base + "comments/", {"comment_html": f"<p>✅ Approved by {name_of}.{(' ' + dnote) if dnote else ''}</p>"})
                who.json("PATCH", base, {"state_id": states["Approved"]["id"]}, ok=(200, 204))
            else:
                who.json("POST", base + "comments/", {"comment_html": f"<p>❌ Rejected by {name_of}.{(' ' + dnote) if dnote else ''}</p>"})
                who.json("PATCH", base, {"state_id": states["Rejected"]["id"]}, ok=(200, 204))
        created += 1
    log(f"  leave requests: {created} created, {len(MOCK_LEAVE) - created} already present or skipped")


# --------------------------------------------------------------------------- OKRs

def period_bounds(kind, today):
    """(name, start, end) of the current year / quarter / month, as dates."""
    if kind == "year":
        return str(today.year), date(today.year, 1, 1), date(today.year, 12, 31)
    if kind == "quarter":
        q = (today.month - 1) // 3
        end_month = q * 3 + 3
        return (f"Q{q + 1} {today.year}", date(today.year, q * 3 + 1, 1),
                date(today.year, end_month, calendar.monthrange(today.year, end_month)[1]))
    if kind == "month":
        return (today.strftime("%B %Y"), date(today.year, today.month, 1),
                date(today.year, today.month, calendar.monthrange(today.year, today.month)[1]))
    raise ValueError(kind)


def ensure_cycles(admin, slug, project_id, kinds):
    """One Plane cycle per period kind, for the current year / quarter / month. Returns {kind: cycle}."""
    existing = {c["name"]: c for c in as_list(admin.json("GET", f"/api/workspaces/{slug}/projects/{project_id}/cycles/"))}
    today = datetime.now().astimezone().date()
    out = {}
    for kind in kinds:
        name, start, end = period_bounds(kind, today)
        cycle = existing.get(name)
        if not cycle:
            cycle = admin.json("POST", f"/api/workspaces/{slug}/projects/{project_id}/cycles/", {
                "name": name, "start_date": start.isoformat(), "end_date": end.isoformat(),
                "description": f"Period type: {kind}. OKR period created by seed.py; http://localhost/okrs reads periods from cycles.",
            })
            log(f"  period created: {name} ({kind}, {start} to {end})")
        elif cycle.get("status") == "COMPLETED":
            log(f"  warning: period {name} has already ended; Plane will refuse new work items in it")
        out[kind] = cycle
    return out


def department_people(name, people):
    """Keys of everyone in a top-level department and its sub-departments (only those in `people`)."""
    def walk(node):
        _, keys, children = node
        out = list(keys)
        for child in children:
            out += walk(child)
        return out
    for dept in DEPARTMENTS:
        if dept[0] == name:
            return [k for k in dict.fromkeys(walk(dept)) if k in people]
    return []


def ensure_modules(admin, slug, project_id, people):
    """One module per top-level department, with its lead and members. Returns {name: module}."""
    existing = {m["name"]: m for m in as_list(admin.json("GET", f"/api/workspaces/{slug}/projects/{project_id}/modules/"))}
    out = {}
    for name, _, _ in DEPARTMENTS:
        member_ids = sorted(people[k]["id"] for k in department_people(name, people))
        lead_key = DEPARTMENT_LEADS.get(name)
        lead_id = people[lead_key]["id"] if lead_key in people else None
        module = existing.get(name)
        if not module:
            module = admin.json("POST", f"/api/workspaces/{slug}/projects/{project_id}/modules/", {
                "name": name, "description": f"OKRs of the {name} department.", "status": "in-progress",
                "lead_id": lead_id, "member_ids": member_ids,
            })
            log(f"  module created: {name} ({len(member_ids)} members)")
        elif sorted(module.get("member_ids") or []) != member_ids:
            admin.json("PATCH", f"/api/workspaces/{slug}/projects/{project_id}/modules/{module['id']}/",
                       {"member_ids": member_ids, "lead_id": lead_id}, ok=(200, 204))
        out[name] = module
    return out


def num(v):
    return ("%g" % v) if isinstance(v, (int, float)) else str(v)


def kr_description_html(start, target, unit, current, updated_on, note=""):
    """The single definition of the key-result description that /okrs parses and rewrites."""
    html = (f"<p>Start: {num(start)} · Target: {num(target)} · Unit: {unit}</p>"
            f"<p>Current: {num(current)} (updated {updated_on})</p>")
    return html + (f"<p>{note}</p>" if note else "")


def ensure_okrs(sessions, slug, project_id, labels, states, cycles, modules, people):
    """Objectives (level label, owner, parent = alignment) and their key results, in their period's
    cycle and department's module, with check-in comments. Idempotent on (name, parent_id)."""
    base = f"/api/workspaces/{slug}/projects/{project_id}/"
    admin = sessions["maya"]
    existing = {(i["name"], i.get("parent_id")): i for i in list_issues(admin, slug, project_id)}
    today = datetime.now().astimezone().date().isoformat()
    nodes, to_cycle, to_module = {}, {}, {}
    n_obj = n_kr = n_checkins = 0

    def attach(issue, cycle, department):
        if not issue.get("cycle_id"):
            to_cycle.setdefault(cycle["id"], []).append(issue["id"])
        module = modules.get(department) if department else None
        if module and module["id"] not in (issue.get("module_ids") or []):
            to_module.setdefault(module["id"], []).append(issue["id"])

    for spec in MOCK_OKRS:
        if spec["owner"] not in people:
            continue  # "you" without --invite
        owner = people[spec["owner"]]
        setter = sessions.get(spec["set_by"]) or admin
        setter_name = people.get(spec["set_by"], people["maya"])["name"]
        cycle = cycles[spec["period"]]
        aligned = spec["aligned_to"]
        if isinstance(aligned, tuple):
            aligned = next((k for k in aligned if k in nodes), None)
        parent = nodes.get(aligned) if aligned else None
        parent_id = parent["id"] if parent else None
        dates = {"start_date": cycle["start_date"][:10], "target_date": cycle["end_date"][:10]}
        has_checkins = any(ci for *_, ci in spec["krs"])
        wanted = {"name": spec["title"], "assignee_ids": [owner["id"]], "label_ids": [labels[spec["level"]]], "parent_id": parent_id}
        node = existing.get((spec["title"], parent_id))
        if node:
            if set(node.get("assignee_ids") or []) != {owner["id"]} or set(node.get("label_ids") or []) != {labels[spec["level"]]}:
                setter.json("PATCH", base + f"issues/{node['id']}/", wanted, ok=(200, 204))
        else:
            node = setter.json("POST", base + "issues/", {
                **wanted, **dates, "state_id": states["In progress" if has_checkins else "Active"]["id"],
                "description_html": f"<p>{spec['details'] or spec['title']}</p>"
                                    f"<p><em>{spec['level']} objective, set by {setter_name} for {owner['name']}. "
                                    f"Period: {cycle['name']}. Aligned to: {parent['name'] if parent else 'nothing (top level)'}.</em></p>",
            })
            n_obj += 1
        nodes[spec["key"]] = node
        attach(node, cycle, spec["department"])

        currents = spec.get("current", {})
        owner_session = sessions.get(spec["owner"]) or setter
        for title, start, target, unit, checkins in spec["krs"]:
            kr = existing.get((title, node["id"]))
            if not kr:
                current = checkins[-1][0] if checkins else currents.get(title, start)
                kr = setter.json("POST", base + "issues/", {
                    "name": title, "parent_id": node["id"], "assignee_ids": [owner["id"]], "label_ids": [labels["Key result"]],
                    "state_id": states["In progress" if checkins else "Active"]["id"], **dates,
                    "description_html": kr_description_html(start, target, unit, current, today),
                })
                n_kr += 1
                for value, note in checkins:
                    owner_session.json("POST", base + f"issues/{kr['id']}/comments/",
                                       {"comment_html": f"<p>📈 Check-in: {num(value)}{(' · ' + note) if note else ''}</p>"})
                    n_checkins += 1
            attach(kr, cycle, spec["department"])

    for cycle_id, ids in to_cycle.items():
        admin.json("POST", base + f"cycles/{cycle_id}/cycle-issues/", {"issues": ids}, ok=(200, 201))
    for module_id, ids in to_module.items():
        admin.json("POST", base + f"modules/{module_id}/issues/", {"issues": ids}, ok=(200, 201))
    log(f"  objectives: {n_obj} created · key results: {n_kr} created · check-ins: {n_checkins} posted · "
        f"{sum(len(v) for v in to_cycle.values())} work item(s) placed in periods")


# --------------------------------------------------------------------------- departments

def ensure_departments(admin, slug, project_id, people_by_key):
    existing = {(i["name"], i.get("parent_id")): i for i in list_issues(admin, slug, project_id)}
    created = 0

    def ensure(name, keys, children, parent_id):
        nonlocal created
        keys = [k for k in keys if k in people_by_key]
        assignee_ids = [people_by_key[k]["id"] for k in keys]
        names = ", ".join(f"{people_by_key[k]['first']} {people_by_key[k]['last']}".strip() for k in keys) or "nobody yet"
        kind = "Sub-department" if parent_id else "Department"
        payload = {
            "name": name,
            "parent_id": parent_id,
            "assignee_ids": assignee_ids,
            "description_html": f"<p><strong>{kind}.</strong> People: {names}.</p>"
                                f"<p>Sub-departments are the sub-work-items of this item; "
                                f"people in the department are its assignees.</p>",
        }
        issue = existing.get((name, parent_id))
        if issue:
            admin.json("PATCH", f"/api/workspaces/{slug}/projects/{project_id}/issues/{issue['id']}/",
                       {"assignee_ids": assignee_ids}, ok=(200, 201, 204))
        else:
            issue = admin.json("POST", f"/api/workspaces/{slug}/projects/{project_id}/issues/", payload)
            existing[(name, parent_id)] = issue
            created += 1
        for child_name, child_keys, grandchildren in children:
            ensure(child_name, child_keys, grandchildren, issue["id"])

    for name, keys, children in DEPARTMENTS:
        ensure(name, keys, children, None)
    log(f"  departments: {created} created, {len(existing) - created} already present")


# --------------------------------------------------------------------------- shifts (clock history)

def build_shifts(people_by_key):
    """Deterministic mock shifts (fixed RNG seed). Times are generated in this machine's
    local timezone (clock-ins land around 9 am on screen) and emitted as UTC."""
    rng = random.Random(20261124)
    local_tz = datetime.now().astimezone().tzinfo
    now = datetime.now(local_tz).replace(microsecond=0)
    today = now.date()
    utc = lambda dt: dt.astimezone(timezone.utc).isoformat(timespec="seconds")
    shifts = []
    for key, profile in CLOCK_PROFILES.items():
        if profile is None:
            continue
        person = people_by_key[key]
        last_day = today - timedelta(days=profile["last"])
        for offset in range(profile["span"], -1, -1):
            day = last_day - timedelta(days=offset)
            if day.weekday() >= 5:  # weekends off
                continue
            clock_in = datetime.combine(day, datetime.min.time(), tzinfo=local_tz).replace(hour=8) \
                + timedelta(minutes=rng.randint(40, 85))
            clock_out = clock_in + timedelta(hours=8, minutes=rng.randint(-20, 75))
            still_open = (day == today and clock_out > now) or (profile.get("open") and offset == 0)
            shifts.append({
                "email": person["email"],
                "name": f"Shift · {person['first']} {person['last']} · {clock_in.strftime('%a %d %b %Y')}",
                "in": utc(clock_in),
                "out": None if still_open else utc(clock_out),
                "note": (f"<p>Clocked in {clock_in.strftime('%H:%M')}"
                         + ("" if still_open else f", clocked out {clock_out.strftime('%H:%M')}")
                         + " (mock data).</p>"),
            })
    shifts.sort(key=lambda s: s["in"])
    return shifts


ORM_SHIFTS_CODE = r'''
import json, os
from datetime import datetime
from plane.db.models import Workspace, Project, State, Issue, IssueAssignee, IssueLabel, Label, User

DATA = json.load(open(os.environ["SEED_FILE"]))
ws = Workspace.objects.get(slug=DATA["slug"])
project = Project.objects.get(workspace=ws, identifier=DATA["identifier"])
started = State.objects.filter(project=project, group="started").order_by("sequence").first()
completed = State.objects.filter(project=project, group="completed").order_by("sequence").first()
label, _ = Label.objects.get_or_create(workspace=ws, project=project, name=DATA["label"], defaults={"color": "#898781"})

old = Issue.objects.filter(project=project, label_issue__label=label)
removed = old.count()
old.delete()

users = {u.email: u for u in User.objects.filter(email__in={s["email"] for s in DATA["shifts"]})}
parse = lambda s: datetime.fromisoformat(s) if s else None
created = 0
for s in DATA["shifts"]:
    u = users[s["email"]]
    clock_in, clock_out = parse(s["in"]), parse(s["out"])
    issue = Issue.objects.create(
        workspace=ws, project=project, name=s["name"], description_html=s["note"],
        state=completed if clock_out else started,
        start_date=clock_in.date(), target_date=clock_out.date() if clock_out else None,
        created_by=u, updated_by=u,
    )
    IssueAssignee.objects.create(workspace=ws, project=project, issue=issue, assignee=u, created_by=u)
    IssueLabel.objects.create(workspace=ws, project=project, issue=issue, label=label, created_by=u)
    # Back-date through the ORM: created_at is the clock in, completed_at the clock out.
    Issue.objects.filter(id=issue.id).update(created_at=clock_in, updated_at=clock_out or clock_in, completed_at=clock_out)
    created += 1
print(f"  shifts: {created} created, {removed} earlier mock shift(s) removed (label '{DATA['label']}')")
'''


def seed_shifts(slug, people_by_key):
    shifts = build_shifts(people_by_key)
    seed_file = os.path.join(HERE, "seed-shifts.json")
    with open(seed_file, "w", encoding="utf-8") as fh:
        json.dump({"slug": slug, "identifier": ATT_PROJECT["identifier"], "label": SEED_LABEL, "shifts": shifts}, fh, indent=1)
    log(f"  wrote {len(shifts)} shifts to {seed_file}")
    # The api container can read the file through the plane-app bind mount? No: it has none, so
    # stream it in over stdin together with the code.
    with open(seed_file, encoding="utf-8") as fh:
        payload = fh.read()
    code = "import os, tempfile\n" \
           "_f = tempfile.NamedTemporaryFile('w', suffix='.json', delete=False); _f.write(" + json.dumps(payload) + "); _f.close()\n" \
           "os.environ['SEED_FILE'] = _f.name\n" + ORM_SHIFTS_CODE
    log(django_shell(code))


# --------------------------------------------------------------------------- main

def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--invite", action="append", default=[], metavar="EMAIL[:ROLE]",
                    help="existing Plane account to add to the workspace and both projects (role 20=admin, 15=member, 5=guest)")
    ap.add_argument("--reset-passwords", action="store_true",
                    help="first reset every mock account's password to the one in mock-users.json (via the api container)")
    ap.add_argument("--shifts-only", action="store_true",
                    help="only regenerate the mock clock history (relative to today); needs a previous full run")
    ap.add_argument("--workspace-name", default=WORKSPACE["name"], help=f"company / workspace name (default: {WORKSPACE['name']})")
    ap.add_argument("--workspace-slug", default=WORKSPACE["slug"], help=f"workspace slug in Plane's URLs (default: {WORKSPACE['slug']})")
    args = ap.parse_args()
    WORKSPACE["name"], WORKSPACE["slug"] = args.workspace_name, args.workspace_slug

    password, known = load_or_create_credentials()
    people_by_key = {p["key"]: p for p in PEOPLE}

    if args.shifts_only:
        log("Clock history only")
        seed_shifts(WORKSPACE["slug"], people_by_key)
        return

    # Persist the password before any account is created, so an interrupted run never strands accounts.
    write_credentials(password, PEOPLE)

    if args.reset_passwords:
        log("0/10 Resetting mock account passwords")
        reset_passwords(password, PEOPLE)
        known = {p["email"] for p in PEOPLE}

    log("1/10 Accounts")
    sessions = {}
    for p in PEOPLE:
        sessions[p["key"]] = sign_in_or_up(p, password, p["email"] in known)
        if p is ADMIN:
            # Invite everyone before the other accounts sign up.
            log("2/10 Workspace")
            ws = ensure_workspace(sessions["maya"])
            invite(sessions["maya"], ws["slug"], [(q["email"], ROLE_MEMBER) for q in PEOPLE if q is not ADMIN])
            log("3/10 Mock people")
    write_credentials(password, PEOPLE)

    slug = ws["slug"]
    for p in PEOPLE:
        if p is ADMIN:
            continue
        if not ensure_membership(sessions[p["key"]], slug, p["email"]):
            raise RuntimeError(f"{p['email']} did not join workspace /{slug}")

    log("4/10 Projects and members")
    admin = sessions["maya"]
    members = [p for p in PEOPLE if p is not ADMIN]
    dept = ensure_project(admin, slug, DEPT_PROJECT, adopt_sample=True)
    att = ensure_project(admin, slug, ATT_PROJECT)
    apr = ensure_project(admin, slug, APR_PROJECT)
    lve = ensure_project(admin, slug, LEAVE_PROJECT)
    okr = ensure_project(admin, slug, OKR_PROJECT)
    projects = (dept, att, apr, lve, okr)
    for project in projects:
        ensure_project_members(admin, slug, project["id"], members)
    you = None
    for item in args.invite:
        email, _, role = item.partition(":")
        member = add_existing_member(email, int(role or ROLE_ADMIN), slug, [p["id"] for p in projects])
        if member and not you:
            you = member
    people = {p["key"]: {"id": p["id"], "name": f"{p['first']} {p['last']}"} for p in PEOPLE}
    if you:
        people["you"] = {"id": you["id"], "name": you["name"]}
        people_by_key["you"] = {"id": you["id"], "first": you["name"], "last": ""}

    log("5/10 Department tree")
    ensure_departments(admin, slug, dept["id"], people_by_key)

    log("6/10 Org chart (custom_org_chart table in Plane's database, via org-api)")
    rows = org_chart_rows(you)
    ensure_org_chart(admin, slug, people, rows)

    log("7/10 Approval requests")
    type_labels = ensure_labels(admin, slug, apr["id"], [(name, color) for name, _, color in APPROVAL_TYPES])
    apr_states = ensure_states(admin, slug, apr["id"], APR_STATES, "Pending")
    ensure_requests(sessions, slug, apr["id"], type_labels, apr_states, people, rows)

    log("8/10 Leave requests")
    leave_labels = ensure_labels(admin, slug, lve["id"], LEAVE_TYPES)
    leave_states = ensure_states(admin, slug, lve["id"], LEAVE_STATES, "Pending")
    ensure_leave(sessions, slug, lve["id"], leave_labels, leave_states, people, rows)

    log("9/10 OKRs (objectives, key results, periods)")
    okr_labels = ensure_labels(admin, slug, okr["id"], OKR_LEVELS + [OKR_KR_LABEL])
    okr_states = ensure_states(admin, slug, okr["id"], OKR_STATES, "Active")
    cycles = ensure_cycles(admin, slug, okr["id"], ["year", "quarter", "month"])
    modules = ensure_modules(admin, slug, okr["id"], people)
    ensure_okrs(sessions, slug, okr["id"], okr_labels, okr_states, cycles, modules, people)

    log("10/10 Clock history (shifts in the Attendance project)")
    seed_shifts(slug, people_by_key)

    log("")
    log(f"Done. Workspace: {BASE}/{slug}")
    log(f"  Departments: {BASE}/{slug}/projects/{dept['id']}/issues/")
    log(f"  Attendance:  {BASE}/{slug}/projects/{att['id']}/issues/")
    log(f"  Org chart:   {BASE}/org  (table custom_org_chart)")
    log(f"  Approvals:   {BASE}/{slug}/projects/{apr['id']}/issues/")
    log(f"  Leave:       {BASE}/{slug}/projects/{lve['id']}/issues/")
    log(f"  OKRs:        {BASE}/{slug}/projects/{okr['id']}/issues/")
    log(f"Mock sign-in details: {CREDENTIALS_FILE}")


if __name__ == "__main__":
    try:
        main()
    except RuntimeError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        sys.exit(1)
