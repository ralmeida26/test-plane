#!/usr/bin/env python3
"""Seed a local Plane instance with a mock motor-claims company: mock people, the company's role
map (levels, departments, roles, who holds which role), tasks and tickets, approval requests, leave
requests, OKRs and a year's worth of mock clock in/out history, all stored in Plane and its database.

Standard library only. Run from the host:

    python3 -I plane-app/mock/seed.py [--invite you@example.com[:ROLE]] [--workspace-name NAME --workspace-slug SLUG]
                                      [--structure FILE] [--shifts-only] [--reset-passwords]

What it creates (idempotent: re-running updates rather than duplicates):
  * mock accounts (sign-up through Plane's own auth), credentials in mock-users.json
  * workspace "Northwind Claims" (slug `northwind-claims`, override with --workspace-*), created the
    way God mode creates one, through Plane's ORM: workspaces are created in God mode only (org-api
    refuses the web app's request), so it is owned by the instance admin, the account that set up
    the instance, with the mock admin as a workspace admin
  * project "Attendance" (identifier ATT): one work item per shift. Its creation
    time is the clock in, and moving it to Done sets Plane's completed_at, which
    is the clock out. Mock shifts are back-dated through Plane's ORM (the API
    will not accept past timestamps) and tagged with the label "mock-data".
  * the role map in Plane's own Postgres (tables custom_level, custom_department,
    custom_role, custom_person; not a project): the company's ladder of levels, its
    departments, the roles with the role each reports to, and who holds which role.
    It is read from mock/structure.json (or --structure FILE) and loaded through the
    org-api service (POST /org/api/structure/import), so the same rules apply as on
    http://localhost/org. Reporting lines are derived from it, never stored.
  * project "Tasks" (identifier TSK), set up by org-api (POST /org/api/tasks/setup): six
    statuses, every member, plus the workspace's system bot user and its API key
    (org/bootstrap_system.py in the api container). Then, through org-api like a person
    would: the claim chain of task types (Register claim -> First survey -> Authorise
    repair -> Settle payout -> Close claim with the customer) and three standalone types,
    the intake template "New motor claim", three claims at different points of the chain
    (each Done waits for org-api's scheduler to create the next task) and nine tickets
    between people and team queues.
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
    leads reporting to them. Without it the Head of Claims role is vacant and
    those leads report to the role above it (Maya).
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

# The role map (levels, departments, roles, who holds which role) is not in this file: it is
# mock/structure.json, loaded through org-api. "you" in its people list is the account passed with
# --invite: the Head of Claims. Without --invite that role is vacant, so the three claims team
# leads report to the role above it (Maya). Reporting lines are read back from GET /org/api/chart.
STRUCTURE_FILE = os.path.join(HERE, "structure.json")
# Request types: (label, levels of approval up the reporting line, label colour)
# Tasks (project TSK, created by org-api). A motor claim runs through a chain of task types: when
# one is Done, org-api creates the next one for the lead of its default team.
#   (name, default team, default priority, turnaround in working days, next type, description)
TASK_TYPES = [
    ("Register claim", "Claim handling", "medium", 1, "First survey", "Check the policy, open the claim file and confirm cover."),
    ("First survey", "Surveying", "high", 3, "Authorise repair", "Inspect the vehicle and write the survey report."),
    ("Authorise repair", "Workshop network", "medium", 2, "Settle payout", "Agree the estimate with the workshop and authorise the repair."),
    ("Settle payout", "Finance & payouts", "high", 2, "Close claim with the customer", "Pay the workshop or the customer."),
    ("Close claim with the customer", "Customer care", "low", 1, None, "Confirm with the customer that the claim is settled."),
    ("Customer callback", "Customer care", "medium", 1, None, "Call a customer back."),
    ("Workshop audit", "Workshop network", "low", 10, None, "Visit a partner workshop and check its repairs."),
    ("Payroll query", "People", "medium", 2, None, "A question about pay or payslips."),
]
# Types the scheduler creates by itself, one ticket per week or month (org-api's slow pass).
RECURRING_TYPES = {"Workshop audit": "monthly"}
# Saved filters of the Tasks page: (person, name, filter, pinned to the home page).
SAVED_FILTERS = [
    ("carol", "My team's overdue", {"view": "team", "overdue": "1"}, True),
    ("carol", "Unassigned in my team", {"view": "team", "owner": "none"}, True),
    ("maya", "Everything overdue", {"view": "all", "overdue": "1"}, True),
    ("grace", "Tickets I wait for", {"view": "waiting"}, True),
]
INTAKE_TEMPLATES = [
    {"name": "New motor claim", "description": "A new claim: creates the claim record and its first task.",
     "title_pattern": "Claim {reference}: {customer}", "first": ["Register claim"],
     "fields": [{"key": "reference", "label": "Claim reference", "required": True},
                {"key": "customer", "label": "Customer", "required": True},
                {"key": "vehicle", "label": "Vehicle"},
                {"key": "incident", "label": "What happened"}]},
]
# Claims entered through the intake form. `advance` = how many tasks of the chain are already Done
# (each Done makes org-api create the next task); `then` = status given to the task that is open now.
MOCK_CLAIMS = [
    {"by": "nia", "advance": 0, "then": None,
     "values": {"reference": "NW-2041", "customer": "Amara Diallo", "vehicle": "Toyota Corolla 2019, white", "incident": "Rear-ended at a junction"}},
    {"by": "grace", "advance": 1, "then": "in_progress",
     "values": {"reference": "NW-2038", "customer": "Jonas Weber", "vehicle": "VW Golf 2021, grey", "incident": "Hail damage to roof and bonnet"}},
    {"by": "nia", "advance": 2, "then": None,
     "values": {"reference": "NW-2035", "customer": "Lucia Marino", "vehicle": "Fiat 500 2020, red", "incident": "Scraped a bollard, left door"}},
]
# Tickets from one person to another (or to a team queue when owner is None).
#   (creator, name, type or None, owner or None, status, deadline in days from today or None, priority or None, blocked reason)
MOCK_TICKETS = [
    ("carol", "Call Mr Weber back about the courtesy car", "Customer callback", "grace", "todo", 1, None, None),
    ("grace", "Chase the police report for NW-2041", None, None, "backlog", 3, "high", None),
    ("nia", "Customer asks for a copy of the survey report (NW-2035)", "Customer callback", None, "backlog", 1, None, None),
    ("david", "Workshop audit: Eastside Motors", "Workshop audit", "farid", "in_progress", 9, None, None),
    ("ines", "Reconcile October workshop payouts", None, "kwame", "in_progress", -2, "high", None),
    ("priya", "Update the leave policy page", None, None, "backlog", 10, "low", None),
    ("alice", "Re-inspect the Corolla at Eastside Motors", None, "henry", "blocked", 2, None, "Waiting for the workshop to strip the bumper"),
    ("alice", "Photos for the NW-2035 survey report", None, "henry", "done", 0, None, None),
    ("maya", "Monthly claims backlog report", None, "carol", "todo", 4, "high", None),
]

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
    {"key": "priya", "first": "Priya", "last": "Nair", "email": "priya.nair@example.com"},  # HR Manager: may edit the chart
]

# The OKR modules: name, people (keys), children. (The departments themselves, and who is in
# which, are in structure.json; the OKR page keeps one module per top-level department.)
DEPARTMENTS = [
    ("Claims", ["you"], [  # "you" = the --invite account, Head of Claims
        ("Claim handling", ["carol", "bob", "grace"], []),
        ("Surveying", ["alice", "elena", "henry"], []),
        ("Workshop network", ["david", "farid"], []),
    ]),
    ("Finance & payouts", ["ines", "kwame"], []),
    ("Customer care", ["nia"], []),
    ("People", ["priya"], []),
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
    "priya": dict(last=0, span=60),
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
DEPARTMENT_LEADS = {"Claims": "you", "Finance & payouts": "ines", "Customer care": "nia", "People": "priya", "Executive office": "maya"}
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


def auth_form_paced(session, path, email, password):
    """One sign-in or sign-up attempt, paced; when Plane still answers RATE_LIMIT_EXCEEDED (someone
    else signed in from this machine in the same minute), wait out the window and try once more."""
    pace_auth()
    ok, err = session.auth_form(path, email, password)
    if not ok and "RATE_LIMIT" in str(err):
        log("  (rate limited by Plane; waiting 62s and trying again)")
        time.sleep(62)
        _auth_calls[:] = [time.time()]
        ok, err = session.auth_form(path, email, password)
    return ok, err


def sign_in_or_up(person, password, known):
    """Return an authenticated Session for the person, creating the account if needed.
    `known` says the account was created by an earlier run, so sign-in is tried first."""
    s = Session(person["key"])
    first, second = ("/auth/sign-in/", "/auth/sign-up/") if known else ("/auth/sign-up/", "/auth/sign-in/")
    ok, err = auth_form_paced(s, first, person["email"], password)
    if not ok:
        ok, err2 = auth_form_paced(s, second, person["email"], password)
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
    """The mock company's workspace, as the mock admin sees it. Workspaces are created in God mode only
    (org/workspaces.py refuses POST /api/workspaces/), so it is created the way God mode does it."""
    for ws in as_list(admin.json("GET", "/api/users/me/workspaces/")):
        if ws["slug"] == WORKSPACE["slug"]:
            log(f"  workspace exists: {ws['name']} (/{ws['slug']})")
            return ws
    create_workspace_as_instance_admin(WORKSPACE["name"], WORKSPACE["slug"], ADMIN["email"])
    for ws in as_list(admin.json("GET", "/api/users/me/workspaces/")):
        if ws["slug"] == WORKSPACE["slug"]:
            return ws
    raise RuntimeError(f"workspace /{WORKSPACE['slug']} exists but {ADMIN['email']} does not see it")


def workspace_limit():
    """org-api's GET /org/api/workspaces/limit: {limit, reached, message}. No sign-in needed."""
    with urllib.request.urlopen(BASE + "/org/api/workspaces/limit", timeout=30) as resp:
        return json.loads(resp.read())


def create_workspace_as_instance_admin(name, slug, admin_email, organization_size="2-10"):
    """Create a workspace the way God mode does (Plane's POST /api/instances/workspaces/), through Plane's
    ORM in the api container: owned by the instance admin, who is its first admin member, and with the
    account `admin_email` as a workspace admin too. No sample project, as in God mode. Idempotent.
    org-api's workspace limit (MAX_WORKSPACES) is respected: the limit is asked first and a full
    installation stops here with org-api's own sentence."""
    limit = workspace_limit()
    if limit.get("reached"):
        raise RuntimeError(f"{limit['message']} To seed another workspace next to the existing one, set MAX_WORKSPACES=3 "
                           "(or 0) in plane-app/plane.env and recreate org-api.")
    code = (
        "import json, os\n"
        "from plane.db.models import User, Workspace, WorkspaceMember\n"
        "from plane.license.models import InstanceAdmin\n"
        "from plane.utils.cache import invalidate_cache_directly\n"
        "name, slug, size, admin_email = os.environ['W_NAME'], os.environ['W_SLUG'], os.environ['W_SIZE'], os.environ['W_ADMIN']\n"
        "ia = InstanceAdmin.objects.filter(deleted_at__isnull=True).select_related('user').order_by('created_at').first()\n"
        "if not ia:\n"
        "    raise SystemExit('no instance admin yet: set up the instance in God mode (http://localhost/god-mode/) first')\n"
        "admin = User.objects.filter(email=admin_email).first()\n"
        "if not admin:\n"
        "    raise SystemExit('no account for ' + admin_email)\n"
        "ws = Workspace.objects.filter(slug=slug, deleted_at__isnull=True).first()\n"
        "made = ws is None\n"
        "if made:\n"
        "    ws = Workspace.objects.create(name=name, slug=slug, owner=ia.user, organization_size=size)\n"
        "for user in (ia.user, admin):\n"
        "    wm, created = WorkspaceMember.objects.get_or_create(workspace=ws, member=user, defaults={'role': 20})\n"
        "    if not created and (wm.role != 20 or not wm.is_active):\n"
        "        wm.role = 20; wm.is_active = True; wm.save()\n"
        "for path in ('/api/workspaces/', '/api/users/me/workspaces/', f'/api/workspaces/{slug}/members/'):\n"
        "    invalidate_cache_directly(path=path, url_params=False, user=False, multiple=True)\n"
        "print('WORKSPACE_JSON', json.dumps({'id': str(ws.id), 'name': ws.name, 'slug': ws.slug, 'owner': ia.user.email, 'created': made}))\n"
    )
    out = django_shell(code, {"W_NAME": name, "W_SLUG": slug, "W_SIZE": organization_size, "W_ADMIN": admin_email})
    for line in out.splitlines():
        if line.startswith("WORKSPACE_JSON "):
            ws = json.loads(line[len("WORKSPACE_JSON "):])
            log(f"  workspace {'created' if ws['created'] else 'exists'}, as God mode would create it: {ws['name']} (/{ws['slug']}), "
                f"owned by the instance admin {ws['owner']}; {admin_email} is a workspace admin")
            return ws
    raise RuntimeError(f"could not create the workspace /{slug}:\n{out}")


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
        # Plane seeds every new workspace with a sample project named after it. A caller that passes
        # adopt_sample takes that project over (name, identifier, description) and empties it.
        found = next((p for p in projects if p["name"].lower() in (spec["name"].lower(), WORKSPACE["name"].lower())), None)
        if found:
            found = admin.json("PATCH", f"/api/workspaces/{slug}/projects/{found['id']}/",
                               {"name": spec["name"], "identifier": spec["identifier"], "description": spec["description"]})
            log(f"  adopted Plane's sample project '{found['name']}' and set its identifier to {found['identifier']}")
            sample = list_issues(admin, slug, found["id"])
            for issue in sample:
                admin.json("DELETE", f"/api/workspaces/{slug}/projects/{found['id']}/issues/{issue['id']}/", ok=(200, 204))
            if sample:
                log(f"  removed {len(sample)} sample work item(s)")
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

def load_structure_file(path, people_by_key, you):
    """The structure document for org-api, from structure.json. Entries of its "people" list name a
    mock person by key ("person": "bob"; "you" is the --invite account) or give full_name and email
    themselves. A key that is not present in this run ("you" without --invite) is left out, which
    leaves that role vacant."""
    try:
        with open(path, encoding="utf-8") as fh:
            doc = json.load(fh)
    except (OSError, ValueError) as exc:
        raise RuntimeError(f"cannot read the structure file {path}: {exc}")
    if not isinstance(doc, dict) or not isinstance(doc.get("levels"), list):
        raise RuntimeError(f"{path} is not a structure document: it needs a \"levels\" list")
    out = {k: v for k, v in doc.items() if not k.startswith("_")}
    placed = []
    for entry in doc.get("people") or []:
        key = entry.get("person")
        if not key:
            placed.append(entry)
            continue
        if key == "you":
            if you:
                placed.append({"full_name": you["name"], "email": you["email"], "user_id": you["id"], "role": entry.get("role")})
            continue
        person = people_by_key.get(key)
        if not person:
            raise RuntimeError(f"{path}: \"person\": \"{key}\" is not one of the mock people in seed.py")
        placed.append({"full_name": f"{person['first']} {person['last']}", "email": person["email"],
                       "user_id": person["id"], "role": entry.get("role")})
    out["people"] = placed
    return out


def ensure_structure(admin, slug, doc):
    """Load the role map through org-api (POST /org/api/structure/import): levels, departments and
    roles are matched by name and people by login, so a second run changes nothing."""
    try:
        result = admin.json("POST", f"/org/api/structure/import?workspace={slug}", {"structure": doc})
    except RuntimeError as exc:
        if "-> 4" in str(exc):  # org-api answered: a rule in the file is broken, show its message
            raise
        raise RuntimeError("the org-api service is not reachable (" + str(exc)[:120] + "). Start it with: "
                           "docker compose -f plane-app/docker-compose.yaml --env-file plane-app/plane.env up -d org-api")
    created = result.get("created") or {}
    log("  role map: " + (", ".join(f"{n} new {k}" for k, n in created.items() if n) or "nothing new")
        + f" (of {len(doc['levels'])} levels, {len(doc.get('departments') or [])} departments, "
          f"{len(doc.get('roles') or [])} roles, {len(doc['people'])} people in the file)")


def chart_rows(admin, slug, people):
    """(person key, manager key, class, role name) for everyone in the chart who has a login, read back
    from org-api, so the mock requests follow the same derived reporting lines the pages show."""
    key_of = {p["id"]: key for key, p in people.items()}
    chart = admin.json("GET", f"/org/api/chart?workspace={slug}")
    return [(key_of[p["user_id"]], key_of.get(p.get("manager_user_id")), p.get("role"), p.get("title"))
            for p in chart.get("people", []) if p["user_id"] in key_of]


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


# --------------------------------------------------------------------------- tasks (org-api)

def org(session, method, path, payload=None, slug=None, ok=(200, 201)):
    """One call to org-api for the mock workspace."""
    sep = "&" if "?" in path else "?"
    return session.json(method, f"/org/api{path}{sep}workspace={slug or WORKSPACE['slug']}", payload, ok=ok)


def ensure_system_user(slug):
    """The workspace's system bot user and API key (plane-app/org/bootstrap_system.py, in the api container)."""
    with open(os.path.join(PLANE_APP_DIR, "org", "bootstrap_system.py")) as fh:
        out = django_shell(fh.read(), {"SYS_SLUG": slug, "SYS_PROJECTS": "TSK,ATT"})
    for line in out.splitlines():
        log("  " + line.strip())


def ensure_task_setup(admin, slug):
    result = org(admin, "POST", "/tasks/setup", {}, slug)
    log("  tasks project: " + ("; ".join(result["done"]) or "already set up") + f" ({result['project']['identifier']})")
    ensure_system_user(slug)
    meta = org(admin, "GET", "/tasks/meta", slug=slug)
    if not meta["ready"] or not meta["system_user"]:
        raise RuntimeError(f"tasks are not ready after setup: missing statuses {meta['missing_statuses']}, system user {meta['system_user']}")
    return meta


def ensure_task_types(admin, slug, meta):
    dept = {d["name"]: d["id"] for d in meta["departments"]}
    have = {t["name"]: t for t in org(admin, "GET", "/task-types", slug=slug)["types"] if not t["retired_at"]}
    created = 0
    for name, team, priority, days, _next, text in TASK_TYPES:
        if name not in have:
            have[name] = org(admin, "POST", "/task-types", {
                "name": name, "description": text, "default_department_id": dept.get(team), "default_priority": priority,
                "turnaround_days": days}, slug)["type"]
            created += 1
    linked = 0
    for name, _team, _priority, _days, nxt, _text in TASK_TYPES:
        want = have[nxt]["id"] if nxt else None
        if have[name]["next_type_id"] != want:
            have[name] = org(admin, "PATCH", f"/task-types/{have[name]['id']}", {"next_type_id": want}, slug)["type"]
            linked += 1
    recurring = 0
    for name, every in RECURRING_TYPES.items():
        if have[name]["recurrence"] != every:
            have[name] = org(admin, "PATCH", f"/task-types/{have[name]['id']}", {"recurrence": every}, slug)["type"]
            recurring += 1
    log(f"  task types: {created} created, {linked} chain link(s) set, {recurring} made recurring, {len(TASK_TYPES)} in the seed")
    return have


def ensure_intake_templates(admin, slug, types):
    have = {t["name"]: t for t in org(admin, "GET", "/intake-templates", slug=slug)["templates"]}
    created = updated = 0
    for spec in INTAKE_TEMPLATES:
        if spec["name"] not in have:
            have[spec["name"]] = org(admin, "POST", "/intake-templates", {
                "name": spec["name"], "description": spec["description"], "title_pattern": spec["title_pattern"],
                "fields": spec["fields"], "first_type_ids": [types[n]["id"] for n in spec["first"]]}, slug)["template"]
            created += 1
            continue
        # an older run (or a hand-made template of the same name) may differ from the seed: bring it in line
        now, want = have[spec["name"]], {"description": spec["description"], "title_pattern": spec["title_pattern"],
                                         "fields": [{"required": False, **f} for f in spec["fields"]],
                                         "first_type_ids": [types[n]["id"] for n in spec["first"]]}
        diff = {k: v for k, v in want.items() if now.get(k) != v}
        if diff:
            have[spec["name"]] = org(admin, "PATCH", f"/intake-templates/{now['id']}", diff, slug)["template"]
            updated += 1
    log(f"  intake templates: {created} created, {updated} brought in line, {len(INTAKE_TEMPLATES)} in the seed")
    return have


def ensure_saved_filters(sessions, slug):
    created = 0
    for who, name, spec, pinned in SAVED_FILTERS:
        have = {f["name"] for f in org(sessions[who], "GET", "/filters", slug=slug)["filters"]}
        if name not in have:
            org(sessions[who], "POST", "/filters", {"name": name, "filter": {k: v for k, v in spec.items() if v}, "pinned": pinned}, slug)
            created += 1
    log(f"  saved filters: {created} created, {len(SAVED_FILTERS)} in the seed")


def run_rules(admin, slug):
    """org-api's slow pass, now instead of within five minutes: this month's recurring ticket,
    escalation of the overdue ticket, due-tomorrow and overdue notifications."""
    ran = org(admin, "POST", "/rules/run", {}, slug)["ran"]
    log("  rules run now: " + ", ".join(f"{k} {v}" for k, v in ran.items()))


def wait_for_next(session, slug, task_id, seconds=90):
    """The task org-api's scheduler creates after `task_id` was set to Done (None when it never came)."""
    deadline = time.time() + seconds
    while time.time() < deadline:
        detail = org(session, "GET", f"/tasks/{task_id}", slug=slug)
        if detail["next"]:
            return detail["next"]
        time.sleep(3)
    return None


def ensure_claims(sessions, slug, templates, people):
    """Mock claims through the intake form, each advanced along the chain by the people who own its tasks."""
    admin = sessions["maya"]
    key_of = {p["id"]: key for key, p in people.items()}
    template = templates["New motor claim"]
    created = 0
    for claim in MOCK_CLAIMS:
        ref = claim["values"]["reference"]
        found = org(admin, "GET", f"/tasks?view=all&parents=1&q={urllib.parse.quote(ref)}", slug=slug)["tasks"]
        if any(t["is_parent"] for t in found):
            continue
        made = org(sessions[claim["by"]], "POST", f"/intake-templates/{template['id']}/submit", {"values": claim["values"]}, slug)
        created += 1
        task = made["tasks"][0]
        for _ in range(claim["advance"]):
            actor = sessions.get(key_of.get(task["owner_user_id"]), admin)
            org(actor, "PATCH", f"/tasks/{task['id']}", {"status": "in_progress"}, slug)
            org(actor, "PATCH", f"/tasks/{task['id']}", {"status": "done"}, slug)
            nxt = wait_for_next(actor, slug, task["id"])
            if not nxt:
                log(f"  ! {made['parent']['key']}: no follow-up after \"{task['name']}\" within 90 s "
                    "(is the org-api scheduler running, and Plane's worker container?)")
                break
            task = nxt
        else:
            if claim["then"]:
                actor = sessions.get(key_of.get(task["owner_user_id"]), admin)
                org(actor, "PATCH", f"/tasks/{task['id']}", {"status": claim["then"]}, slug)
        log(f"  claim {made['parent']['key']} \"{made['parent']['name']}\": now at \"{task['name']}\"")
    log(f"  claims: {created} created, {len(MOCK_CLAIMS)} in the seed")


def ensure_tickets(sessions, slug, types, people, today):
    admin = sessions["maya"]
    existing = {t["name"] for t in org(admin, "GET", "/tasks?view=all", slug=slug)["tasks"]}
    created = 0
    for creator, name, type_name, owner, status, due, priority, blocked in MOCK_TICKETS:
        if name in existing:
            continue
        body = {"name": name, "confirm": True}
        if type_name:
            body["type_id"] = types[type_name]["id"]
        if owner:
            body["owner_user_id"] = people[owner]["id"]
        if due is not None:
            body["deadline"] = (today + timedelta(days=due)).isoformat()
        if priority:
            body["priority"] = priority
        try:
            task = org(sessions[creator], "POST", "/tasks", body, slug)["task"]
        except RuntimeError as exc:
            if "on approved leave" not in str(exc):
                raise
            # the owner is off today (the mock leave is relative to today): the ticket waits in the queue instead
            log(f"  \"{name}\": {people[owner]['name']} is on approved leave today, left in the team queue")
            body.pop("owner_user_id")
            owner, status = None, "backlog"
            task = org(sessions[creator], "POST", "/tasks", body, slug)["task"]
        created += 1
        actor = sessions[owner] if owner else sessions[creator]
        steps = {"in_progress": ["in_progress"], "blocked": ["in_progress", "blocked"], "done": ["in_progress", "done"]}.get(status, [])
        for step in steps:
            body = {"status": step}
            if step == "blocked" and blocked:
                body["blocked_reason"] = blocked
            org(actor, "PATCH", f"/tasks/{task['id']}", body, slug)
    log(f"  tickets: {created} created, {len(MOCK_TICKETS)} in the seed")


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
                    help="existing Plane account to add to the workspace and every project (role 20=admin, 15=member, 5=guest); "
                         "the first one becomes the Head of Claims in the org chart")
    ap.add_argument("--structure", default=STRUCTURE_FILE, metavar="FILE",
                    help="the company's role map to load: levels, departments, roles and who holds which role "
                         "(default: mock/structure.json; same format as GET /org/api/structure/export)")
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
    att = ensure_project(admin, slug, ATT_PROJECT)
    apr = ensure_project(admin, slug, APR_PROJECT)
    lve = ensure_project(admin, slug, LEAVE_PROJECT)
    okr = ensure_project(admin, slug, OKR_PROJECT)
    projects = (att, apr, lve, okr)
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

    log("5/10 Role map (levels, departments, roles and people, via org-api)")
    ensure_structure(admin, slug, load_structure_file(args.structure, people_by_key, you))
    rows = chart_rows(admin, slug, people)

    log("6/10 Tasks (project TSK, system user, task types, intake template, claims, tickets, saved filters, rules, via org-api)")
    task_meta = ensure_task_setup(admin, slug)
    task_types = ensure_task_types(admin, slug, task_meta)
    templates = ensure_intake_templates(admin, slug, task_types)
    ensure_claims(sessions, slug, templates, people)
    ensure_tickets(sessions, slug, task_types, people, date.today())
    ensure_saved_filters(sessions, slug)
    run_rules(admin, slug)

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
    log(f"  Attendance:  {BASE}/{slug}/projects/{att['id']}/issues/")
    log(f"  Org chart:   {BASE}/org  (role map tables custom_level, custom_department, custom_role, custom_person)")
    log(f"  Tasks:       {BASE}/tasks  (project TSK; task types and intake templates on {BASE}/admin)")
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
