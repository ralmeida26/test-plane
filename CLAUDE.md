# test-plane- working rules

The project is `plane-selfhost/`: a stock Plane Community Edition v1.5.0 self-host (`setup.sh`,
Docker Compose) plus the Northwind Claims company apps layered on top: six static pages under
`plane-app/static/` (org chart, clock in / out, attendance analytics, leave & absence, approvals,
OKRs), the `org-api` sidecar (`plane-app/org/`), the launcher script (`plane-app/static/apps.js`),
the mock-data seed (`plane-app/mock/seed.py`) and the custom Caddy/compose wiring. Operator notes are
in `plane-selfhost/README.md`.

## The technical documentation module is part of every change

`plane-selfhost/plane-app/static/docs.html` is the **technical source of truth** for this project:
every feature, the file and runtime structure, routing, the launcher, each app, the data model, the
database structure, the Plane API usage, operations, the seed, configuration, glossary, FAQ and known
caveats. It is served at http://localhost/docs and listed as **Technical docs** in the 9-dot launcher.

**Rule: any change to the project is also made in `docs.html`, in the same change.** A change is not
finished until the document says the same thing as the system. This applies to:

- a new, changed or removed feature, button, label, message, status, rule or edge case in any page;
- a new, renamed or removed file, route (`Caddyfile`), service or mount (`docker-compose.yaml`),
  environment variable of note, launcher tile (`apps.js`), or `org-api` endpoint;
- a change to how a concept maps onto Plane (labels, states, assignees, comments, descriptions),
  to a text format a page parses or writes, to a project description policy, to `custom_org_chart`
  or to which Plane tables / API endpoints are used;
- a change to the seed (people, departments, requests, flags, steps);
- a Plane upgrade (version in the edition badge, hero and services table; re-check DOM anchors);
- anything noticed to be inconsistent (add it to "Known inconsistencies and caveats"; remove it when fixed).

For each change: update every chapter that describes it (start from the Feature inventory, which has
one row per feature, then the app chapter, Project structure, Runtime/Routing, Data model/Database/
Plane API, Configuration reference), quote UI text, file names, identifiers and regular expressions
exactly as the code has them, add a Glossary entry for a new term and an FAQ entry for a likely
question, update **both** "Last updated" dates (hero `.meta` and sidebar `.foot`), add a line at the
top of the changelog (`<footer class="docfoot">`), then regenerate the PDFs with
`plane-app/static/docs/export-pdf.sh` and open http://localhost/docs to check the chapter, a deep link
to the section, and both the `member` and `admin` views (`?audience=`).

Pure internals (a comment, a refactor with no behaviour change, formatting) do not need an entry,
except that a changed file name or line count still updates the file table.

Never put secrets in the document: no values from `plane.env`, no password from
`plane-app/mock/mock-users.json`. Name the file, not its contents.

## Applying changes to the running system

- Pages under `plane-app/static/` are bind-mounted: edit and reload, no restart.
- `Caddyfile` → recreate the proxy; `org/server.py` → recreate `org-api`; `web/index.html` → recreate `web`:
  `docker compose -f plane-app/docker-compose.yaml --env-file plane-app/plane.env up -d --no-deps --force-recreate <service>`
  (run from `plane-selfhost/`).
- Run the seed from `plane-selfhost/` with `python3 -I plane-app/mock/seed.py …`.
- The custom pages find their projects by identifier (`DEPT`, `ATT`, `APR`, `LVE`, `OKR`); keep those.
