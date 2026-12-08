"""One workspace per installation.

Plane lets every signed-in person create a workspace of their own (POST /api/workspaces/) and the
instance admin create one in God mode (POST /api/instances/workspaces/). The company rule: an
installation holds MAX_WORKSPACES workspaces (1 unless the operator sets the variable; 0 means no
limit). Once that many exist, nobody creates another one, the instance admin included. Workspaces
that are already there stay, also when there are more of them than the limit.

Plane's only setting for this stops everybody except the instance admin, and has no number. So the
proxy (Caddyfile) sends Plane's two create requests here instead of to Plane; below the limit they
are handed on to Plane as they came. Plane's pages take the "Create workspace" entries away, and
show a "disabled" card instead of the form, when the instance says workspace creation is disabled
(config.is_workspace_creation_disabled in GET /api/instances/). That answer is sent through here
too and the flag is set once the limit is reached, so the pages offer nothing that would be refused.

  POST /org/api/workspaces/create                 was POST /api/workspaces/
  POST /org/api/workspaces/create?via=instance    was POST /api/instances/workspaces/   (God mode)
  GET  /org/api/workspaces/instance               was GET  /api/instances/              (flag set at the limit)
  GET  /org/api/workspaces/limit                  {limit, reached, message} for apps.js, which shows
                                                  the reason on Plane's /create-workspace page

None of them asks for a sign-in or a workspace: the person creating their first workspace is in
none yet, and Plane's instance information is public. Plane still checks who is calling.
"""

import os

import plane
import planelog
from core import ApiError, route

try:
    LIMIT = max(0, int(os.environ.get("MAX_WORKSPACES") or 1))
except ValueError:
    LIMIT = 1
LOCK = 7_770_001            # advisory lock: two people creating the first workspace at the same moment


def existing(conn):
    return conn.execute("SELECT count(*) AS n FROM workspaces WHERE deleted_at IS NULL").fetchone()["n"]


def reached(conn):
    """(the limit is reached, how many workspaces there are)."""
    n = existing(conn)
    return bool(LIMIT) and n >= LIMIT, n


def reason(n):
    allowed = "one workspace" if LIMIT == 1 else f"{LIMIT} workspaces"
    has = "it already exists" if LIMIT == 1 and n == 1 else f"it already has {n}"
    return (f"This installation is limited to {allowed} and {has}. Another workspace cannot be created. "
            "To work in an existing one, ask one of its admins for an invitation.")


@route("POST", "/workspaces/create", write=True, auth=False)
def create(ctx):
    """Plane's body ({"name", "slug", ...}), handed on unchanged while there is room."""
    ctx.conn.execute("SELECT pg_advisory_xact_lock(%s)", (LOCK,))      # held until Plane has answered
    full, n = reached(ctx.conn)
    if full:
        raise ApiError(403, reason(n), error_code="WORKSPACE_LIMIT_REACHED", limit=LIMIT)
    sid = plane.session_cookie(ctx.cookie)
    if not sid:
        raise ApiError(401, "Your Plane session has ended; sign in again")
    path = "/api/instances/workspaces/" if ctx.query.get("via") == "instance" else "/api/workspaces/"
    status, payload = plane.forward(ctx.host, "POST", path, ctx.body, {"Cookie": f"session-id={sid}"})
    made = ctx.conn.execute("SELECT id, name, slug FROM workspaces WHERE id::text = %s AND deleted_at IS NULL",
                            (str(payload.get("id")),)).fetchone() if planelog.ok(status) and isinstance(payload, dict) else None
    if made:                                           # the first row of the new workspace's audit log
        planelog.write(ctx, made["id"], [{"area": "workspace", "action": "workspace_created", "entity_type": "workspace",
                                          "entity_id": made["id"], "summary": f"Created the workspace \"{made['name']}\"",
                                          "after": {"name": made["name"], "slug": made["slug"]}}])
    return status, payload


@route("GET", "/workspaces/instance", auth=False)
def instance(ctx):
    """Plane's instance information, with workspace creation shown as disabled at the limit."""
    sid = plane.session_cookie(ctx.cookie)
    status, payload = plane.forward(ctx.host, "GET", "/api/instances/", None, {"Cookie": f"session-id={sid}"} if sid else {})
    if status == 200 and isinstance(payload, dict) and isinstance(payload.get("config"), dict) and reached(ctx.conn)[0]:
        payload["config"]["is_workspace_creation_disabled"] = True
    return status, payload


@route("GET", "/workspaces/limit", auth=False)
def limit(ctx):
    full, n = reached(ctx.conn)
    return {"limit": LIMIT, "reached": full, "message": reason(n) if full else None}
