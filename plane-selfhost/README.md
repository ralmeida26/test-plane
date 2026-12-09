# Plane Community Edition, self-hosted, plus a mock claims company: home, tasks and tickets, org chart, clock in/out, leave, approvals and OKRs

This folder is a stock Plane CE v1.5.0 install made with Plane's own `setup.sh`,
with a handful of extra pages ("apps") served by Plane's proxy and reachable
from a Google-style **9-dot app launcher** in Plane's top bar. Nothing in Plane's
images is modified, and **every piece of data the pages show lives in Plane's
own database**: work items in Plane projects, plus a few `custom_*` tables next
to Plane's. The pages are static HTML. The newer ones (home, tasks, org chart,
clock, admin) go through a small service, `org-api`, that checks the business
rules and the caller's permissions and then writes to Plane's API as that
person; the older ones (leave, approvals, OKRs) call Plane's API directly with
your Plane session.

The mock company is a motor-claims operation: claim handlers run each claim,
surveyors visit twice (first to assess the damage and estimate the repair, then
to sign off the finished repair), approved workshops bid for the repair with
quotes, and the Head of Claims (your account) awards the best bid.

| URL | What it is |
|---|---|
| http://localhost | Plane itself |
| http://localhost/northwind-claims | The **Northwind Claims** workspace (mock company; the slug changes with `--workspace-slug`) |
| http://localhost/home | **Home**: my open tickets by status, due today, overdue, tickets I created that wait on others, my clock with one-click in / out, pinned filters and my notifications; a team lead also sees the team queue and who is in, HR also sees chart changes pending. Also shown on Plane's own workspace home (`#plane-home` shows Plane's) |
| http://localhost/tasks | **Tasks and tickets**: my work, the team queue, created by me, waiting on others, records (claims) with their chain of tasks; list, board, calendar and team board; saved filters, bulk reassign, duplicates, mentions, attachments |
| http://localhost/clock | **Clock in / out**: my clock and shifts; for managers who is in, fixing a shift left open, hours per person and team per week, and long gaps |
| http://localhost/admin | **Admin** (workspace admins and HR): set up tasks, task types and chains, intake templates (also for another system), settings, the scheduled rules, and the audit log |
| http://localhost/blank | **Attendance analytics**: who hasn't clocked in or out for over a year, as a chart and a table |
| http://localhost/leave | **Leave and absence**: request time off, approve your reports' requests, balances per leave type, and a two-week "who is out" calendar |
| http://localhost/approvals | **Approvals**: repair awards, supplementary estimates, payouts and spend that travel up the reporting line; approve or reject what is waiting on you |
| http://localhost/okrs | **OKRs**: objectives and key results per period, check-ins, scores and the company → department → individual alignment tree |
| http://localhost/docs | **Technical documentation**: every feature, the project and runtime structure, the data model and the database, as a paginated reader with PDF exports under `/docs/pdf/`. Must be updated with every change to the project (see below) |
| http://localhost/org | **Org chart**: the company's role map. A chart centred on you (up to your managers, down to your reports), a team view, a roles view and your own profile; HR and workspace admins set up the levels, departments, roles and people on its Structure and People tabs. The **Org chart** item in Plane's own sidebar, between Home and Drafts, opens the same chart inside Plane |
| the 9-dot button in Plane's top bar | **Apps launcher**: opens any of the pages above inside Plane's page area, with Plane's sidebar and top bar left in place (⌘-click a tile for the full page) |
| http://localhost/org/api/… | JSON API of the `org-api` service: the role map, who reports to whom, permissions (see `plane-app/org/orgchart.py`) |

## Run / stop

```bash
./setup.sh start
./setup.sh stop
```

`./setup.sh` also takes `restart`, `logs`, `backup` and `upgrade`.

## How it is modelled in Plane

Plane CE has no org chart or time tracking, so the seed uses what Plane does have:

* **Workspace** `Northwind Claims` is the company.
* **Project** `Attendance` (identifier `ATT`) holds the clock history. **Each
  work item is one shift**, assigned to the person. Clocking in creates it in
  the *In Progress* state, so its creation time is the clock in. Clocking out
  moves it to *Done*, so Plane's `completed_at` is the clock out. The shift's
  start date and due date carry the same dates, and the description repeats the
  times, so the shift reads naturally inside Plane too.

* **Project** `Tasks` (identifier `TSK`) holds tasks and tickets. **Each work
  item is one task**: its single assignee is the owner (none = waiting in the
  team queue), its due date is the deadline, its label is the task type, its
  parent is the record it belongs to (a claim, a case). Six states: Backlog,
  To do, In progress, Blocked (a second state in Plane's "started" group),
  Done, Cancelled. The type, team, chain links, moved marker and escalation of
  each task are kept by org-api in `custom_task`; task types and intake
  templates in `custom_task_type` and `custom_intake_template`. See "Tasks,
  tickets and the rules" below.

* **The org chart is a role map in custom tables in Plane's own PostgreSQL
  database** (not a Plane project), and it is the company's own: nothing about
  it is fixed in code.
  * **Levels** (`custom_level`) are the company's ladder, top to bottom, with
    any names and any length: Managing director → Head → Team lead → Officer
    here; CEO → VP → AVP → Senior manager → Analyst in the second example file.
  * **Departments** (`custom_department`) each have one lead role.
  * **Roles** (`custom_role`) have a name, a department, a level and the one
    role they report to. A role may only report to a role on a higher level;
    skipping levels is allowed.
  * **People** (`custom_person`) hold one role, have a start date and, when
    they leave, an end date, and are linked to a Plane login (or not yet).
  * **Who reports to whom is derived, never stored**: a person's manager is
    whoever holds the role their role reports to. A vacant role resolves to its
    acting holder, then to the role above. A department's parent is the
    department of the role its lead role reports to.
  * **Permissions** (create tickets, assign, reassign, edit the chart, fix
    shifts, assignment scope, visibility scope) are set once per level, can be
    overridden on a single role, and are otherwise automatic: whoever leads
    others may assign in their own department and sees it and everything below.
    "HR" is simply a level or role that may edit the chart. Workspace admins
    (role 20 in `workspace_members`) can always do everything.

  Plane's REST API cannot read custom tables, so a small service, `org-api`
  (`plane-app/org/`, Plane's backend image, psycopg), serves them at
  `/org/api/`: it checks the caller's Plane session with Plane's own
  `/api/users/me/`. `plane-app/org/schema.sql` holds the table definitions, run
  on every service start. Every change to the chart is written to an audit
  table (`custom_audit`) with the values before and after. The whole structure
  can be exported and imported as one JSON file
  (`GET /org/api/structure/export`, `POST /org/api/structure/import`; the
  `/org` page has no import or export buttons), so another company starts from a file:
  `plane-app/mock/structure.json` is Northwind's, and
  `plane-app/mock/structure-example-corporate.json` is a differently shaped one.
  The earlier person-reports-to-person table, `custom_org_chart`, is no longer
  read; `plane-app/org/migrate_legacy.sql` copies a hand-edited one into the
  role map once. The older pages (leave, approvals, OKRs) still call
  `GET /org/api/chart`, which answers in the shape it always had.
* **Project** `Approvals` (identifier `APR`) holds approval requests. **Each
  work item is a request**: its label is the type, its assignee is the person
  whose approval it is waiting for, every decision is a comment, and its state
  is *Pending*, *In review*, *Approved* or *Rejected* (Plane's default states,
  renamed). The policy lives in the project's description as "Type = levels"
  pairs, for example `Repair award = 2; Expense = 1; Payout above authority = all`:
  how many levels up the requester's reporting line must approve. Edit it in
  Plane's project settings and the page follows. With the mock org chart a
  repair coordinator's award request goes to the Workshop Network Manager and
  then to the Head of Claims.
* **Project** `Leave and absence` (identifier `LVE`) holds leave requests.
  **Each work item is one request**: its label is the leave type, its start and
  due dates are the first and last day off, its assignee is the manager it is
  waiting for (one level: the requester's direct manager from the org chart),
  the decision is a comment, and the state is *Pending*, *Approved* or
  *Rejected*. Allowances per type live in the project description
  (`Annual leave = 22; Sick leave = 10; …`, working days per year); the page
  computes used, pending and remaining days from the approved requests.

* **Project** `OKRs` (identifier `OKR`) holds objectives and key results.
  **An objective is a work item** with a level label (*Company*, *Department*,
  *Individual*), its owner as assignee and, as parent, the objective it aligns
  to. **A key result is a sub-work-item** of its objective labelled *Key result*,
  whose description carries `Start: … · Target: … · Unit: …` and a
  `Current: … (updated YYYY-MM-DD)` line. **A period is a cycle** (quarter, month
  or year, told apart by its dates; several can coexist). **A department is a
  module.** Check-ins are `📈 Check-in: <value> · <note>` comments; closing is a
  `🏁 Closed with score <0..1>` comment plus the *Closed* state. States are
  Draft, Active, In progress, Closed, Dropped. The RAG thresholds are read from
  the project description (`On track = 0.7; At risk = 0.4`).

Open any of these projects in Plane and you are looking at the same data the
custom pages show. Group the Attendance list by assignee for a per-person
timesheet; open a request to read its approval trail as comments. The org
chart is the one thing Plane's UI does not show itself: the **Org chart** app
opens `/org`, where HR and workspace admins also edit it, or query the
`custom_level`, `custom_department`, `custom_role` and `custom_person` tables
directly.

### Tasks, tickets and the rules

org-api (`plane-app/org/`) checks every task rule before anything reaches
Plane: one owner; nobody on approved leave today; a confirmation above the
open-task limit; a reason for a changed deadline; the team follows an owner
from another department; a ticket for someone the creator may not assign to
drops on that person's team queue instead. A person's write goes to Plane's
session API as that person, so Plane's history shows who did it. What nobody
clicked (the next task of a chain, recurring tickets, escalation, a leaver's
tasks back to the queue, intake from another system) is done by a **system
user**, a Plane bot with an API key, created once per workspace by
`plane-app/org/setup-system.sh <slug>` (the seed runs it); Plane's history
shows those changes as "System".

A scheduler thread inside org-api (`plane-app/org/rules.py`) reads Plane's
activity log every 15 seconds, so changes made in Plane's own screens get the
same treatment: next task in the chain, start date on In progress, one owner,
the team, the parent record following its tasks, and the in-app notifications
(assigned, reassigned, mentioned, my ticket done). Every five minutes, or at
once from the Admin page, it also sends due-tomorrow and overdue notices,
escalates overdue tickets (team lead, then the role above), archives closed
tickets after a set number of days, creates weekly and monthly recurring
tickets, flags shifts left open and reminds people to clock in or out. It
only runs for workspaces that have the Tasks project and the system user.

Limits and thresholds (open-task limit, flag hours, fix window, escalation
and archive days, usual clock-in and late clock-out times, the company's word
for a ladder step) are per-workspace settings
on the Admin page (`custom_setting`). Notifications are in-app; each person
can choose email or both, which is stored but **no email is sent yet**.

### The app launcher and the sidebar item

Plane's web app is a compiled React bundle, so neither its top bar nor its
sidebar can be configured. Instead the `web` container serves a copy of Plane's
`index.html` (`plane-app/web/index.html`, bind-mounted over the original) that
carries one extra tag, `<script src="/apps/launcher.js" defer>`. That script
(`plane-app/static/apps.js`, served by the proxy) does two things:

* It puts a **9-dot "Apps" button** at the right end of Plane's top bar (a clone
  of Plane's own icon buttons, so it matches the theme). The popover lists the
  apps: Org chart, Clock in / out, Attendance, Leave and absence, Approvals,
  OKRs, Technical docs. Add an app by adding a line to the `APPS` list at the top of the script.
* It clones the Drafts item in each sidebar, relabels it "Org chart", and keeps
  it in place when Plane re-renders.

Opening an app adds `#app=<id>` to the current address and mounts the page
(`/leave?embed=1&workspace=<slug>&theme=<light|dark>`, an iframe) inside
Plane's page area, next to the sidebar and under the top bar, so both stay
usable; clicking anything else in Plane, or the Back button, closes it, and
reloading an address that ends in `#app=…` reopens it. The page gets the
workspace Plane is showing and Plane's theme; in embed mode it hides its own
header and opens links to Plane in the top window. Plane has no route of its
own for these pages (an unknown route shows Plane's 404 page without the
sidebar), which is why the address uses a hash. Every page also works on its
own at its URL. **After every Plane upgrade run `plane-app/web/update-index.sh`**:
it copies the new image's `index.html` (whose asset file names change with
each release) and re-adds the tag; then recreate the `web` container.

### Survey jobs (Surveyor project) and clock-in by curl

The Head of Claims creates a work item in the **Surveyor** project (identifier
`SRV`) in Plane's own screens: the claim details as `Label: value` lines in the
description (`Claim:`, `Customer:`, `Vehicle:`, `Location:` …), the deadline as
the due date, the assessment type as a label (Motor, Property, Re-inspection).
New items start in *Ready for survey*. There is no assessment app yet, so the
surveyor's two events are sent with curl:

```bash
export PLANE_API_KEY=...        # token of a member of the Surveyor project; never in a file
plane-app/surveyor/survey.sh pick    SRV-12 surveyor@example.com   # add as assignee, In survey, start date, clock-in
plane-app/surveyor/survey.sh submit  SRV-12                        # clock-out, Submitted
plane-app/surveyor/survey.sh release SRV-12                        # give it back (closes the visit, surveyor unassigned)
plane-app/surveyor/survey.sh show    SRV-12                        # surveyor, assignees, visits with their times
```

`PLANE_URL` (default `http://localhost`) and `PLANE_WORKSPACE` (default
`axxion`) choose the instance. The clock-in and clock-out are two comments,
"Clocked in by @surveyor." and "Clocked out by @surveyor, assessment
submitted.", with `external_source` `surveyor-clock` and `external_id`
`SRV-12:in:1` / `SRV-12:out:1`. **Their time stamps are the exact times**:
Plane's start and due dates hold a day only, and Community Edition has no
custom fields. Plane refuses a second comment with the same id, so a repeated
call records nothing twice. The token used so far belongs to the bot account
*Assessment app* (`assessment_app_<workspace id>`, a member of the Surveyor
project only, token label `survey.sh` in `api_tokens`); the surveyors must be
members of the Surveyor project to be assigned. Their hours appear on
`/blank` under **Surveyors**: per surveyor and day, first clock in, last clock
out, attendance day and time on survey, in the workspace's time zone.

The Surveyor project's default work item template, **Workshop survey** (see
below), makes the workshop's name and address mandatory on every new job, and
requires it to be assigned to the holder of the org chart's role "Head of
CLaims" (Leon today) and nobody else. `pick` therefore adds the surveyor next
to the Head of Claims instead of refusing an assigned job (any job in *Ready
for survey* can be picked), and `release` takes only the surveyor off again
(not someone who was assigned before the pick: their clock-in comment says
"(already assigned)"). Who did a visit is the mention in its clock-in comment.

### Work item templates (project settings → Templates)

Plane Community Edition has no work item templates and no custom fields. A
project's admins keep templates under **Templates** in Plane's project settings
(the page is `static/worktemplates.html`, opened there by `apps.js`): a name,
whether it is the project's default, a title with `{Field}` placeholders, a
description, state, priority, labels, assignees, and **fields** (text, number,
date or choice; optional or required), and an **assignee rule**: *An assignee
is required* and *Who may be assigned* (anyone, or whoever holds one role of
the org chart when the work item is created; the create form assigns that
person). Plane's "Create new work item" form then
shows a template picker and the fields; their values are written into the
description as `Label: value` lines under `Template: <name>`, and Save is held
back while a required field is empty.

The rule is enforced by org-api (`org/templates.py`, table
`custom_work_item_template`) for every new work item, whatever creates it: the
create form, a quick add, a copy, a draft, the public API. Caddy sends Plane's
three create requests (`@workitemcreate`, `@drafttoissue`,
`@apiworkitemcreate`) to org-api first; a work item missing a required line is
refused with 400 `TEMPLATE_FIELDS_REQUIRED` and a sentence naming the fields,
and so is one whose assignees break the template's assignee rule (the
assignees Plane would keep, else the project's default assignee, checked
against the role's holders today); anything else goes on to Plane unchanged.
There is no fallback: while org-api is down no work item can be created. An API
client adds the lines itself:

```
<p>Template: Workshop survey</p><p>Workshop name: …</p><p>Workshop address: …</p>
```

and, for Workshop survey, the Head of Claims' user id in `assignees` (public
API) or `assignee_ids` (web app).

The rule holds at creation only (editing the description afterwards is not
checked), and Plane's intake is not covered.

### How an approval moves

1. The requester submits on `/approvals`. The page walks the Org Chart upward
   from them, cuts the chain at the policy's level count, creates the work item
   in *Pending* and assigns it to the first approver.
2. That approver sees it under "Waiting for your approval". *Approve* posts a
   comment and either reassigns the request to the next manager up (state *In
   review*) or, at the last level, moves it to *Approved*. *Reject* posts a
   comment and moves it to *Rejected*.
3. Someone with nobody above them in the chart is approved automatically.

Plane itself does not enforce who may change a request; the page only offers
the buttons to the current assignee.

### How an OKR moves

1. A manager (or the executive, for company and department objectives) creates
   an objective for one of their reports on `/okrs`, picking the period, the
   level, the objective one level up that it aligns to, and the department. Then
   they add key results with a start value, a target and a unit.
2. The owner logs check-ins. Each one is a comment on the key result and also
   rewrites the `Current:` line in its description, so Plane shows the latest
   value too. The first check-in moves the key result (and its objective) to
   *In progress*.
3. Score: key result = `(current − start) / (target − start)`, clamped to 0..1
   (so decreasing targets work too); objective = average of its key results.
   Score ≥ 0.7 is on track, ≥ 0.4 at risk, below that off track.
4. At period end the manager closes the objective with a final score per key
   result (`🏁` comments, *Closed* state), or drops it (`🚫`, *Dropped*).

Plane's own UI refuses overlapping cycles, so overlapping periods (a quarter
inside a year) are created from `/okrs`, which talks to the API directly. Plane
will not add work items to a cycle whose end date has passed.

## Mock data

`plane-app/mock/seed.py` creates everything above: thirteen mock accounts, the
workspace, the four projects, the role map from `plane-app/mock/structure.json`
(four levels, eight departments, fourteen roles and who holds which), which
gives the reporting lines below, eight sample approval requests in
different states, eleven leave requests (some covering today), three OKR periods
(this year, this quarter, this month) with objectives, key results and
check-ins, and a year-plus of shifts designed so some people are flagged:

| Person | Job title | Department | Clock history |
|---|---|---|---|
| Maya Okonkwo (workspace admin) | Managing Director | Executive office | active |
| *you* (`--invite`) | Head of Claims | Claims | your own clock-ins |
| Carol Singh | Claims Team Lead | Claims › Claim handling | active |
| Bob Martinez | Claim Handler | Claims › Claim handling | active (off sick today) |
| Grace Kim | Claim Handler | Claims › Claim handling | never clocked → **flagged** |
| Alice Chen | Chief Surveyor | Claims › Surveying | active |
| Elena Petrova | Motor Surveyor | Claims › Surveying | last shift ~2 years ago → **flagged** |
| Henry Walsh | Motor Surveyor | Claims › Surveying | clocked in 400 days ago, never out → **flagged** |
| David Okafor | Workshop Network Manager | Claims › Workshop network | active |
| Farid Haddad | Repair Coordinator | Claims › Workshop network | last shift 3 weeks ago |
| Ines Moreau | Finance & Payouts Manager | Finance & payouts | active |
| Kwame Mensah | Payments Officer | Finance & payouts | last shift ~14 months ago → **flagged** |
| Nia Thompson | Customer Care Lead | Customer care | active |
| Priya Nair | HR Manager (may edit the org chart) | People | active |

Every department sits under Executive office in the chart, because each lead
role reports, directly or through the Head of Claims, to the Managing Director.
Two roles are vacant on purpose: Customer Care Agent and HR Officer.

Reporting lines: Maya (Executive) → *you* (Head of Claims) → Carol → Bob and
Grace; *you* → Alice → Elena and Henry; *you* → David → Farid; Maya → Ines →
Kwame; Maya → Nia; Maya → Priya. Without `--invite` the Head of Claims role is
vacant, so Carol, Alice and David report to the role above it: Maya.

Approvals: a repair award (Farid, approved by David, now waiting on you), a
supplementary estimate (Elena, approved by Alice, waiting on you), a total-loss
payout (Bob, waiting on Carol), a rejected award, approved expenses and
purchases. Leave: Carol's and Alice's requests wait on you; Bob is off sick
today and Elena is on annual leave this week, so the calendar has something to
show; Henry's unpaid leave was rejected.

OKRs: the annual company objective (Maya: settle claims faster, fairer and
cheaper); Q4 department objectives for Claims (*you*: survey and award times),
Finance & payouts (Ines) and Customer care (Nia), aligned to the company one;
Q4 individual objectives for the team leads and their people, aligned to their
department's; and a monthly "November payout catch-up" for Finance. Check-in
values are chosen so the period shows a mix of on track, at risk and off track.
Your own objective has no check-ins yet, so there is something to log.

To seed the same thing under a real company name, pass `--workspace-name "Acme
Claims" --workspace-slug acme-claims`; the pages find the workspace by its
projects, not its name.

Tasks: the Tasks project, the system user, eight task types (the claim chain
Register claim → First survey → Authorise repair → Settle payout → Close claim
with the customer, plus Customer callback, a monthly Workshop audit and Payroll
query), the intake template "New motor claim", three claims at different
points of their chain, nine tickets between people and teams (one overdue, one
blocked, some waiting in a queue), four saved filters, and one run of the
scheduled rules.

Mock shifts carry the label `mock-data`. Plane's API refuses past timestamps,
so the seed creates them through Plane's ORM (`manage.py shell` in the api
container) and back-dates `created_at` / `completed_at` there. Shifts made from
the clock page are ordinary API writes.

Sign-in details for the mock accounts are in `plane-app/mock/mock-users.json`
(all share one password). Your own Plane account was added to the workspace as
an admin and to every project.

**Caveat (2026-12-08):** the web app takes unique codes only, no passwords, so the seed's sign-up
and sign-in of the mock accounts (`/auth/sign-up/`, `/auth/sign-in/` with the shared password) and
the scenarios' sign-ins are refused by Plane until they sign in another way (a session made through
Plane's shell in the `api` container, or the code Plane keeps in Redis). `--reset-passwords` is
pointless meanwhile.

Re-run the seed any time; it is idempotent:

```bash
python3 -I plane-app/mock/seed.py --invite you@example.com
```

* `--invite EMAIL[:ROLE]` adds an existing Plane account to the workspace and
  every project (role 20 admin, 15 member, 5 guest), and places it in the org
  chart as Head of Claims under Maya, with Carol, Alice and David reporting to it.
* `--workspace-name` / `--workspace-slug` choose the company name and URL slug.
* `--structure FILE` loads another role map instead of `mock/structure.json`
  (same format as `GET /org/api/structure/export`).
* `--shifts-only` regenerates just the mock shifts, relative to today, replacing
  the previous `mock-data` ones and leaving real shifts alone.
* OKR periods are computed from today, so a re-run in a new quarter creates the
  new periods and leaves earlier objectives where they are.
* `--reset-passwords` first resets every mock account's password to the one in
  `mock-users.json`.

## Files added on top of stock Plane

```
plane-app/
  Caddyfile            proxy config: stock Caddyfile + the /home, /tasks, /admin, /clock, /blank, /leave, /approvals, /okrs, /templates, /org, /org/api, /docs, /docs/pdf, /apps/launcher.js, /apps/lib.js and /apps/lib.css routes,
                       and Plane's three work item create requests, sent to org-api first (work item templates)
  docker-compose.yaml  stock compose file + two proxy mounts, the web index.html mount, and the org-api service
  plane.env.example    plane.env with the generated secrets replaced by placeholders (committed; plane.env itself is not)
  make-env.sh          writes plane.env from plane.env.example with fresh secrets (run once on a new machine);
                       the SMTP block at the end of plane.env is yours to fill in before the first start
  static/home.html     home page (my work, my clock, notifications; team and HR sections)
  static/tasks.html    tasks and tickets page
  static/admin.html    admin page (set up, task types, intake templates, settings, audit log)
  static/clock.html    clock in / out page
  static/blank.html    attendance analytics page (Attendance shifts; surveyors' hours from their Surveyor tasks)
  surveyor/survey.sh   surveyor clock-in / clock-out with curl: pick, submit, release, show (Plane's public API)
  static/leave.html    leave and absence page
  static/approvals.html approvals page
  static/okrs.html     OKRs page
  static/worktemplates.html  work item templates of a project (/templates; opened under Templates in Plane's project settings)
  static/org.html      org chart page (my chart, team, roles, people, structure, my profile)
  static/lib.js        shared helper of the pages that talk to org-api (sign-in, workspace, fetch, dialogs, dates)
  static/lib.css       their shared styles
  static/apps.js       the script that adds the 9-dot app launcher and the Org chart item to Plane,
                       and the Templates item in project settings and the template row in Plane's create form
  static/docs.html     technical documentation module (served at /docs; see "Technical documentation" below)
  static/docs/         PDF exports of it (served at /docs/pdf/) and export-pdf.sh, which regenerates them
  web/index.html       Plane's index.html plus that script tag (mounted into the web container)
  web/update-index.sh  regenerates web/index.html from the current frontend image,
                       and admin/index.html (God mode) from the current admin image
  org/server.py        org-api service: HTTP, sign-in check, one transaction per request
  org/core.py          its route table, request context and lookups on Plane's tables
  org/orgchart.py      the org chart endpoints (/org/api/…)
  org/rolemap.py       the role-map rules: reporting lines, permissions, checks (no database)
  org/avail.py         clocked in / on leave / open tasks per person
  org/audit.py         the audit trail
  org/planelog.py      Plane's workspace and project settings pages (General, Members), logged to the audit trail
  org/templates.py     work item templates, and the rule that a new work item carries its template's required fields
  org/settings.py      per-workspace settings (limits, thresholds, the company's words)
  org/tasks.py         tasks: lists, detail, create, assign, take, release, comments, task types, intake templates
  org/taskrules.py     task rules without a database: statuses, working days, escalation steps, recurrence, chain order
  org/tickets.py       bulk reassign, duplicate links, saved filters, search
  org/clock.py         clock in / out, who is in, fixing a shift, hours, long gaps
  org/notify.py        the in-app inbox and each person's notification choices
  org/home.py          the home page's one read, and the audit log viewer
  org/rules.py         the scheduler thread (activity tail every 15 s, slower rules every 5 min)
  org/plane.py         calls to Plane: as the signed-in person, or as the system user
  org/bootstrap_system.py, org/setup-system.sh  create the system user and its API key in a workspace
  org/schema.sql       the custom tables (idempotent, run on every start)
  org/migrate_legacy.sql  one-off copy of the old custom_org_chart table into the role map
  org/import_from_project.sql  one-off import from the old Org Chart project (historical)
  org/tests/           unit tests of the rules and tests of every endpoint against the database
  mock/structure.json  the mock company's role map, loaded by seed.py
  mock/structure-example-corporate.json  a second, differently shaped company (CEO > VP > AVP > Senior manager > Analyst)
  mock/structure-example-bands.json      a third: Band 8 … Band 1, different job titles per department on one band
  mock/seed.py         mock data generator
  mock/scenarios.py    end-to-end checks that sign in as the mock people and drive every flow
  mock/mock-users.json mock account credentials (written by seed.py)
  mock/seed-shifts.json the last generated shift list (written by seed.py)
```

Pages under `static/` are served straight from disk: edit and reload. A change
to `Caddyfile` needs the proxy recreated, and a change to any file under `org/`
needs `org-api` recreated (add it to the command below):

```bash
docker compose -f plane-app/docker-compose.yaml --env-file plane-app/plane.env up -d --no-deps --force-recreate proxy
```

### Tests of the org-api service

```bash
docker compose -f plane-app/docker-compose.yaml --env-file plane-app/plane.env exec -T org-api sh -c 'cd /app && python -m unittest discover -s tests'
```

`tests/test_rolemap.py` and `tests/test_taskrules.py` check the rules without a
database. `tests/test_orgchart_db.py` calls the org chart endpoints against the
real database: each test builds a throw-away workspace with its own users inside
one transaction and rolls it back, so no data is left behind. To run the
database tests on other structures too, pass them as a JSON list:

```bash
docker compose -f plane-app/docker-compose.yaml --env-file plane-app/plane.env exec -T -e ORG_TEST_STRUCTURES="$(python3 -I -c 'import json,sys; print(json.dumps([json.load(open(f)) for f in sys.argv[1:]]))' plane-app/mock/structure.json plane-app/mock/structure-example-corporate.json plane-app/mock/structure-example-bands.json)" org-api sh -c 'cd /app && python -m unittest discover -s tests'
```

### End-to-end scenarios

After the seed, `plane-app/mock/scenarios.py` signs in as the mock people and
drives each flow through the proxy the way the pages do, checking what comes
back (about 200 checks; a few minutes, because it waits for the scheduler):

```bash
python3 -I plane-app/mock/scenarios.py
python3 -I plane-app/mock/scenarios.py --only chart,tickets --quick
```

Workspaces are created in God mode only (`org-api` refuses the web app's
request), and an installation holds one (`MAX_WORKSPACES`, read by `org-api`).
The seed and the scenarios create theirs the way God mode does, through Plane's
ORM in the `api` container, owned by the instance admin
(`seed.create_workspace_as_instance_admin`), and ask `org-api` for the limit
first. The chart group creates two more workspaces: put `MAX_WORKSPACES=3` (or
`0`, no limit) in `plane-app/plane.env` and recreate `org-api` before a first
run, and take it out again afterwards. The seed needs the same on an
installation that already has another workspace.

Groups: `chart` (who may edit, the role-map rules, and the same rules on the
two example companies imported into the workspaces `/scenario-corporate` and
`/scenario-bands`, created on the first run), `tasks`, `tickets`, `clock`.
`--keep` leaves the work items it created. A run leaves audit rows, a new key
on the intake template "New motor claim" and notifications behind; the
script's docstring lists everything.

## Technical documentation

`plane-app/static/docs.html`, served at http://localhost/docs and listed as **Technical docs** in
the 9-dot launcher, is the technical source of truth for this project: every feature, the file and
runtime structure, routing, the launcher, each app, the data model, the database structure, the
Plane API usage, operations, the seed, configuration, a glossary, an FAQ and the known caveats. It is
one self-contained HTML file (no build step) that paginates itself into chapters, with a `member`
and an `admin` reading view (`?audience=`), a print mode (`?print=1`, `&part=<group>`) and PDF
exports in `plane-app/static/docs/` (regenerate with `plane-app/static/docs/export-pdf.sh`, needs
Google Chrome).

**Rule: any change to the project is also made in `docs.html`, in the same change**, together with
the two "Last updated" dates, a changelog line and regenerated PDFs. The full rule and checklist are
in the document's "Keeping this document current" chapter and in `../CLAUDE.md`.

## Running on another computer

The project is a git repository. Its root is the parent folder (`..`, which also holds `CLAUDE.md`
and the Phase 1 PDFs); this folder is `plane-selfhost/` inside it. Not committed, because they hold
secrets or are written per machine: `plane-app/plane.env` (and `plane.env.bak`),
`plane-app/archive/`, `plane-app/backup/`, `plane-app/mock/mock-users.json` and
`plane-app/mock/seed-shifts.json`.

On the new machine, with Docker Desktop and Python 3 installed:

```bash
git clone <repository url> test-plane
cd test-plane/plane-selfhost
plane-app/make-env.sh   # writes plane-app/plane.env from plane.env.example with fresh secrets
# fill in the SMTP block at the end of plane-app/plane.env (EMAIL_HOST, EMAIL_PORT, EMAIL_HOST_USER,
# EMAIL_HOST_PASSWORD, EMAIL_FROM, EMAIL_USE_TLS or EMAIL_USE_SSL): the first account needs it
./setup.sh start        # pulls the v1.5.0 images (setup.sh reads APP_RELEASE from plane.env) and starts everything
```

Then open http://localhost. On a fresh instance Plane first asks you to set up the instance (your
admin account, at http://localhost/god-mode). **Invite first holds for that account too**: the form
asks for your email alone and emails you a link (`org-api` sends it with the instance's SMTP
settings, which Plane loads from `plane.env` on the first start); nothing is saved until you open
the link, valid for 7 days, in the browser where you want to finish. That browser gets the full form
(name, company, password), and no other browser can submit it: knowing the address is not enough.
Plane wants a long password, a phrase of several unrelated words: a short one built on a word, a
name or a year is refused as too weak even when it ticks the checklist, and the notice above the
form says so (God mode itself says nothing). Without working email settings the form says so and
the instance cannot be set up. **Sign-up and
sign-in go by unique code only**: the web app takes no password (`ENABLE_EMAIL_PASSWORD=0` and
`ENABLE_MAGIC_LINK_LOGIN=1` in `plane.env`, loaded at the first start; God mode → Authentication
afterwards), so an invited address is taken only by whoever reads its inbox. That goes for you too:
the password from the setup form is God mode's (http://localhost/god-mode), and the web app emails
you a code (until 2026-12-08 Plane sent an account with a password to a password form it then
refused; `org-api` corrects that at the email step). Workspaces are created
in God mode only: create the company's there (God mode → Workspaces), or let the seed do it the
same way, and seed the mock company with your email:

```bash
python3 -I plane-app/mock/seed.py --invite you@example.com
```

Do **not** run `./setup.sh install` (or `upgrade`) to get started: both replace
`plane-app/docker-compose.yaml` and `plane.env` with stock downloads (see "Upgrading Plane" below).
The data lives in Docker volumes, so a second machine starts empty; `./setup.sh backup` makes the
archives to restore there by hand.

## Upgrading Plane

`./setup.sh upgrade` (and `install`) replaces `plane-app/docker-compose.yaml`
with a fresh download. Afterwards, re-add the two `proxy` volume lines
(`./Caddyfile:/etc/caddy/Caddyfile:ro` and `./static:/srv/static:ro`), the
`web` volume line (`./web/index.html:/usr/share/caddy/html/index.html:ro`) and
the `org-api` service; a previous copy is kept in `plane-app/archive/`. Then run
`plane-app/web/update-index.sh` so the mounted `index.html` matches the new
frontend image. The
custom tables (`custom_*`) live in the Postgres volume, so they survive upgrades;
Plane's migrations never touch them. `Caddyfile` is a copy of the
proxy image's own file plus the custom routes, so after a Plane upgrade compare
it with the new image's `/etc/caddy/Caddyfile`.
