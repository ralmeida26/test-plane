# Plane Community Edition, self-hosted, plus a mock claims company: org chart, clock in/out, leave, approvals and OKRs

This folder is a stock Plane CE v1.5.0 install made with Plane's own `setup.sh`,
with a handful of extra pages ("apps") served by Plane's proxy and reachable
from a Google-style **9-dot app launcher** in Plane's top bar. Nothing in Plane's
images is modified, and **every piece of data the pages show lives in Plane
itself**: the pages are static HTML that read and write through Plane's own API
with your Plane session.

The mock company is a motor-claims operation: claim handlers run each claim,
surveyors visit twice (first to assess the damage and estimate the repair, then
to sign off the finished repair), approved workshops bid for the repair with
quotes, and the Head of Claims (your account) awards the best bid.

| URL | What it is |
|---|---|
| http://localhost | Plane itself |
| http://localhost/northwind-claims | The **Northwind Claims** workspace (mock company; the slug changes with `--workspace-slug`) |
| http://localhost/clock | **Clock in / out** page for the signed-in Plane user |
| http://localhost/blank | **Attendance analytics**: who hasn't clocked in or out for over a year, as a chart and a table |
| http://localhost/leave | **Leave and absence**: request time off, approve your reports' requests, balances per leave type, and a two-week "who is out" calendar |
| http://localhost/approvals | **Approvals**: repair awards, supplementary estimates, payouts and spend that travel up the reporting line; approve or reject what is waiting on you |
| http://localhost/okrs | **OKRs**: objectives and key results per period, check-ins, scores and the company → department → individual alignment tree |
| http://localhost/docs | **Technical documentation**: every feature, the project and runtime structure, the data model and the database, as a paginated reader with PDF exports under `/docs/pdf/`. Must be updated with every change to the project (see below) |
| http://localhost/org | **Org chart**: a visual chart centred on you (view up to managers, down to reports), from a custom table in Plane's database; workspace admins edit it here. The **Org chart** item in Plane's own sidebar, between Home and Drafts, opens the same chart inside Plane |
| the 9-dot button in Plane's top bar | **Apps launcher**: opens any of the pages above inside Plane's page area, with Plane's sidebar and top bar left in place (⌘-click a tile for the full page) |
| http://localhost/org/api/… | JSON API behind the org chart page (see `plane-app/org/server.py`) |

## Run / stop

```bash
./setup.sh start
./setup.sh stop
```

`./setup.sh` also takes `restart`, `logs`, `backup` and `upgrade`.

## How it is modelled in Plane

Plane CE has no org chart or time tracking, so the seed uses what Plane does have:

* **Workspace** `Northwind Claims` is the company.
* **Project** `Departments` (identifier `DEPT`) is the org chart. **Each work
  item is a department.** A sub-department is a *sub-work-item* (its `parent`
  is the department above it), to any depth. **The people in a department are
  the work item's assignees.**
* **Project** `Attendance` (identifier `ATT`) holds the clock history. **Each
  work item is one shift**, assigned to the person. Clocking in creates it in
  the *In Progress* state, so its creation time is the clock in. Clocking out
  moves it to *Done*, so Plane's `completed_at` is the clock out. The shift's
  start date and due date carry the same dates, and the description repeats the
  times, so the shift reads naturally inside Plane too.

* **The reporting hierarchy is a custom table, `custom_org_chart`, in Plane's
  own PostgreSQL database** (not a Plane project). One row per person: the
  Plane user, who they report to, their role (*executive*, *manager*,
  *individual_contributor*) and an optional job title. An executive has no
  manager; any number of manager levels can sit between it and an individual
  contributor. Plane's REST API cannot read a custom table, so a small service,
  `org-api` (`plane-app/org/server.py`, Plane's backend image, psycopg), serves
  it at `/org/api/`: it checks the caller's Plane session with Plane's own
  `/api/users/me/` and allows edits only to workspace admins (role 20 in
  `workspace_members`). `plane-app/org/schema.sql` is the table definition, run
  on every service start; `import_from_project.sql` was the one-off copy from
  the earlier "Org Chart" project, which is no longer used.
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
timesheet; expand sub-work-items in Departments for the tree; open a request to
read its approval trail as comments. The org chart is the one thing Plane's UI
does not show itself: the **Org chart** app opens `/org`, where you
can also edit it as an admin, or query `custom_org_chart` directly.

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

`plane-app/mock/seed.py` creates everything above: twelve mock accounts, the
workspace, all six projects, the departments with sub-departments, people
assigned to them, the reporting lines below, eight sample approval requests in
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

Reporting lines: Maya (Executive) → *you* (Head of Claims) → Carol → Bob and
Grace; *you* → Alice → Elena and Henry; *you* → David → Farid; Maya → Ines →
Kwame; Maya → Nia. Without `--invite`, Carol, Alice and David report to Maya.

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

Mock shifts carry the label `mock-data`. Plane's API refuses past timestamps,
so the seed creates them through Plane's ORM (`manage.py shell` in the api
container) and back-dates `created_at` / `completed_at` there. Shifts made from
the clock page are ordinary API writes.

Sign-in details for the mock accounts are in `plane-app/mock/mock-users.json`
(all share one password). Your own Plane account was added to the workspace as
an admin and to every project.

Re-run the seed any time; it is idempotent:

```bash
python3 -I plane-app/mock/seed.py --invite you@example.com
```

* `--invite EMAIL[:ROLE]` adds an existing Plane account to the workspace and
  every project (role 20 admin, 15 member, 5 guest), and places it in the org
  chart as Head of Claims under Maya, with Carol, Alice and David reporting to it.
* `--workspace-name` / `--workspace-slug` choose the company name and URL slug.
* `--shifts-only` regenerates just the mock shifts, relative to today, replacing
  the previous `mock-data` ones and leaving real shifts alone.
* OKR periods are computed from today, so a re-run in a new quarter creates the
  new periods and leaves earlier objectives where they are.
* `--reset-passwords` first resets every mock account's password to the one in
  `mock-users.json`.

## Files added on top of stock Plane

```
plane-app/
  Caddyfile            proxy config: stock Caddyfile + the /clock, /blank, /leave, /approvals, /okrs, /org, /org/api, /docs, /docs/pdf and /apps/launcher.js routes
  docker-compose.yaml  stock compose file + two proxy mounts, the web index.html mount, and the org-api service
  plane.env.example    plane.env with the generated secrets replaced by placeholders (committed; plane.env itself is not)
  make-env.sh          writes plane.env from plane.env.example with fresh secrets (run once on a new machine)
  static/clock.html    clock in / out page
  static/blank.html    attendance analytics page
  static/leave.html    leave and absence page
  static/approvals.html approvals page
  static/okrs.html     OKRs page
  static/org.html      org chart page (visual chart centred on you; edit as workspace admin)
  static/apps.js       the script that adds the 9-dot app launcher and the Org chart item to Plane
  static/docs.html     technical documentation module (served at /docs; see "Technical documentation" below)
  static/docs/         PDF exports of it (served at /docs/pdf/) and export-pdf.sh, which regenerates them
  web/index.html       Plane's index.html plus that script tag (mounted into the web container)
  web/update-index.sh  regenerates web/index.html from the current frontend image
  org/server.py        org-api service serving the custom_org_chart table
  org/schema.sql       the table definition (idempotent)
  org/import_from_project.sql  one-off import from the old Org Chart project
  mock/seed.py         mock data generator
  mock/mock-users.json mock account credentials (written by seed.py)
  mock/seed-shifts.json the last generated shift list (written by seed.py)
```

Pages under `static/` are served straight from disk: edit and reload. A change
to `Caddyfile` needs the proxy recreated, and a change to `org/server.py` needs
`org-api` recreated (add it to the command below):

```bash
docker compose -f plane-app/docker-compose.yaml --env-file plane-app/plane.env up -d --no-deps --force-recreate proxy
```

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
./setup.sh start        # pulls the v1.5.0 images (setup.sh reads APP_RELEASE from plane.env) and starts everything
```

Then open http://localhost. On a fresh instance Plane first asks you to set up the instance (an
admin account, at http://localhost/god-mode); create your own account after that and seed the mock
company with its email:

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
`custom_org_chart` table lives in the Postgres volume, so it survives upgrades;
Plane's migrations never touch it. `Caddyfile` is a copy of the
proxy image's own file plus the custom routes, so after a Plane upgrade compare
it with the new image's `/etc/caddy/Caddyfile`.
