#!/usr/bin/env python3
"""Org chart API: serves the custom table `custom_org_chart` that lives in Plane's own Postgres.

Runs as the `org-api` compose service (Plane's backend image, which has psycopg) and is reached
through Plane's proxy at /org/api/*. Callers are identified by forwarding their Plane session
cookie to Plane's `/api/users/me/`; permissions come from Plane's workspace_members table.

  GET    /org/api/health
  GET    /org/api/chart?workspace=<slug>             the chart, workspace members, and whether you can edit
  POST   /org/api/people?workspace=<slug>            {user_id, manager_user_id|null, role, title}  (workspace admins)
  DELETE /org/api/people/<user_id>?workspace=<slug>  remove a person; their reports move up to their manager
"""

import json
import logging
import os
import threading
import time
import uuid
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib import error as urlerror
from urllib import parse as urlparse
from urllib import request as urlrequest

import psycopg
from psycopg.rows import dict_row

PLANE_API_URL = os.environ.get("PLANE_API_URL", "http://api:8000").rstrip("/")
PORT = int(os.environ.get("PORT", "8080"))
DSN = "host={} port={} dbname={} user={} password={}".format(
    os.environ.get("PGHOST", "plane-db"), os.environ.get("POSTGRES_PORT", "5432"),
    os.environ.get("PGDATABASE") or os.environ.get("POSTGRES_DB", "plane"),
    os.environ.get("POSTGRES_USER", "plane"), os.environ.get("POSTGRES_PASSWORD", "plane"))
ROLES = ("executive", "manager", "individual_contributor")
ADMIN_ROLE = 20
AUTH_CACHE_SECONDS = 30
HERE = os.path.dirname(os.path.abspath(__file__))

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger("org")


# --------------------------------------------------------------------------- database

def connect():
    return psycopg.connect(DSN, row_factory=dict_row)


def ensure_schema():
    with open(os.path.join(HERE, "schema.sql"), encoding="utf-8") as fh:
        ddl = fh.read()
    with connect() as conn:
        conn.execute(ddl)


def jsonable(value):
    if isinstance(value, dict):
        return {k: jsonable(v) for k, v in value.items()}
    if isinstance(value, list):
        return [jsonable(v) for v in value]
    if isinstance(value, uuid.UUID):
        return str(value)
    if isinstance(value, datetime):
        return value.isoformat()
    return value


def workspace_by_slug(conn, slug):
    return conn.execute("SELECT id, slug, name FROM workspaces WHERE slug = %s AND deleted_at IS NULL", (slug,)).fetchone()


def membership(conn, workspace_id, user_id):
    return conn.execute(
        "SELECT role FROM workspace_members WHERE workspace_id = %s AND member_id = %s AND is_active AND deleted_at IS NULL",
        (workspace_id, user_id)).fetchone()


def chart_rows(conn, workspace_id):
    return conn.execute(
        """SELECT c.user_id, c.manager_user_id, c.role, c.title, c.updated_at,
                  u.display_name, u.first_name, u.last_name
             FROM custom_org_chart c JOIN users u ON u.id = c.user_id
            WHERE c.workspace_id = %s
            ORDER BY lower(u.display_name)""", (workspace_id,)).fetchall()


def member_rows(conn, workspace_id):
    return conn.execute(
        """SELECT u.id AS user_id, u.display_name, u.first_name, u.last_name, wm.role AS workspace_role
             FROM workspace_members wm JOIN users u ON u.id = wm.member_id
            WHERE wm.workspace_id = %s AND wm.is_active AND wm.deleted_at IS NULL AND NOT u.is_bot
            ORDER BY lower(u.display_name)""", (workspace_id,)).fetchall()


# --------------------------------------------------------------------------- Plane auth

_auth_cache, _auth_lock = {}, threading.Lock()


def plane_user(cookie, host):
    if not cookie:
        return None
    now = time.time()
    with _auth_lock:
        hit = _auth_cache.get(cookie)
        if hit and hit[0] > now:
            return hit[1]
    headers = {"Cookie": cookie, "Accept": "application/json"}
    if host:
        headers["Host"] = host
    req = urlrequest.Request(PLANE_API_URL + "/api/users/me/", headers=headers)
    try:
        with urlrequest.urlopen(req, timeout=5) as resp:
            user = json.load(resp)
    except urlerror.HTTPError as exc:
        if exc.code in (401, 403):
            user = None
        else:
            raise
    with _auth_lock:
        if len(_auth_cache) > 1000:
            _auth_cache.clear()
        _auth_cache[cookie] = (now + AUTH_CACHE_SECONDS, user)
    return user


# --------------------------------------------------------------------------- HTTP

class Handler(BaseHTTPRequestHandler):
    server_version = "plane-org/1.0"
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):
        log.info("%s " + fmt, self.client_address[0], *args)

    def send_json(self, code, payload):
        body = json.dumps(jsonable(payload)).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def read_body(self):
        """Consume the body before answering: the proxy reuses upstream connections."""
        if self.headers.get("Transfer-Encoding"):
            self.close_connection = True
            self.send_json(411, {"error": "Content-Length required"})
            return None
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            length = -1
        if length < 0 or length > 65536:
            self.close_connection = True
            self.send_json(413 if length > 0 else 400, {"error": "bad Content-Length"})
            return None
        return self.rfile.read(length) if length else b""

    def same_origin(self):
        origin = self.headers.get("Origin")
        if origin is None:
            return True
        return origin.split("://", 1)[-1].lower() == (self.headers.get("Host") or "").lower()

    def require_user(self):
        try:
            user = plane_user(self.headers.get("Cookie"), self.headers.get("Host"))
        except Exception as exc:
            log.error("auth lookup failed: %s", exc)
            self.send_json(502, {"error": "Could not reach Plane to verify your session"})
            return None
        if not user:
            self.send_json(401, {"error": "Sign in to Plane first"})
            return None
        return user

    def context(self, query, user, conn):
        """Resolve the workspace and the caller's membership; sends the error response itself."""
        slug = (query.get("workspace") or ["departments"])[0]
        ws = workspace_by_slug(conn, slug)
        if not ws:
            self.send_json(404, {"error": f"No workspace '{slug}'"})
            return None
        m = membership(conn, ws["id"], user["id"])
        if not m:
            self.send_json(403, {"error": f"You are not a member of the {ws['name']} workspace"})
            return None
        return ws, m["role"]

    # routes ---------------------------------------------------------------------
    def do_GET(self):
        url = urlparse.urlsplit(self.path)
        query = urlparse.parse_qs(url.query)
        path = url.path.rstrip("/") or "/"
        if path == "/org/api/health":
            return self.send_json(200, {"ok": True})
        if path != "/org/api/chart":
            return self.send_json(404, {"error": "not found"})
        user = self.require_user()
        if not user:
            return
        with connect() as conn:
            ctx = self.context(query, user, conn)
            if not ctx:
                return
            ws, role = ctx
            return self.send_json(200, {
                "workspace": ws, "can_edit": role == ADMIN_ROLE, "me": user["id"],
                "people": chart_rows(conn, ws["id"]), "members": member_rows(conn, ws["id"]),
            })

    def do_POST(self):
        url = urlparse.urlsplit(self.path)
        query = urlparse.parse_qs(url.query)
        raw = self.read_body()
        if raw is None:
            return
        if url.path.rstrip("/") != "/org/api/people":
            return self.send_json(404, {"error": "not found"})
        if not self.same_origin():
            return self.send_json(403, {"error": "origin not allowed"})
        user = self.require_user()
        if not user:
            return
        try:
            body = json.loads(raw.decode("utf-8")) if raw else {}
            if not isinstance(body, dict):
                raise ValueError
        except (ValueError, UnicodeDecodeError):
            return self.send_json(400, {"error": "body must be a JSON object"})
        try:
            person = uuid.UUID(str(body.get("user_id")))
            manager = uuid.UUID(str(body["manager_user_id"])) if body.get("manager_user_id") else None
        except (ValueError, TypeError):
            return self.send_json(400, {"error": "user_id and manager_user_id must be UUIDs"})
        role = body.get("role")
        if role not in ROLES:
            return self.send_json(400, {"error": f"role must be one of {', '.join(ROLES)}"})
        title = (body.get("title") or "").strip()[:255] or None
        if manager == person:
            return self.send_json(400, {"error": "Someone cannot report to themselves"})

        with connect() as conn:
            ctx = self.context(query, user, conn)
            if not ctx:
                return
            ws, caller_role = ctx
            if caller_role != ADMIN_ROLE:
                return self.send_json(403, {"error": "Only workspace admins can change the org chart"})
            if not membership(conn, ws["id"], person):
                return self.send_json(400, {"error": "That person is not a member of the workspace"})
            rows = {r["user_id"]: r for r in chart_rows(conn, ws["id"])}
            if manager:
                if manager not in rows:
                    return self.send_json(400, {"error": "The manager must already be in the org chart"})
                cur, seen = manager, set()
                while cur and cur not in seen:
                    if cur == person:
                        return self.send_json(400, {"error": "That would create a reporting loop"})
                    seen.add(cur)
                    cur = rows[cur]["manager_user_id"] if cur in rows else None
            row = conn.execute(
                """INSERT INTO custom_org_chart (workspace_id, user_id, manager_user_id, role, title)
                   VALUES (%s, %s, %s, %s, %s)
                   ON CONFLICT (workspace_id, user_id) DO UPDATE
                      SET manager_user_id = EXCLUDED.manager_user_id, role = EXCLUDED.role,
                          title = EXCLUDED.title, updated_at = now()
                   RETURNING user_id, manager_user_id, role, title, updated_at""",
                (ws["id"], person, manager, role, title)).fetchone()
            conn.commit()
            return self.send_json(200, {"person": row})

    def do_DELETE(self):
        url = urlparse.urlsplit(self.path)
        query = urlparse.parse_qs(url.query)
        if self.read_body() is None:
            return
        parts = url.path.rstrip("/").split("/")
        if len(parts) != 5 or parts[1:4] != ["org", "api", "people"]:
            return self.send_json(404, {"error": "not found"})
        if not self.same_origin():
            return self.send_json(403, {"error": "origin not allowed"})
        try:
            person = uuid.UUID(parts[4])
        except ValueError:
            return self.send_json(400, {"error": "user_id must be a UUID"})
        user = self.require_user()
        if not user:
            return
        with connect() as conn:
            ctx = self.context(query, user, conn)
            if not ctx:
                return
            ws, caller_role = ctx
            if caller_role != ADMIN_ROLE:
                return self.send_json(403, {"error": "Only workspace admins can change the org chart"})
            row = conn.execute("SELECT manager_user_id FROM custom_org_chart WHERE workspace_id = %s AND user_id = %s",
                               (ws["id"], person)).fetchone()
            if not row:
                return self.send_json(404, {"error": "That person is not in the org chart"})
            moved = conn.execute(
                "UPDATE custom_org_chart SET manager_user_id = %s, updated_at = now() WHERE workspace_id = %s AND manager_user_id = %s",
                (row["manager_user_id"], ws["id"], person)).rowcount
            conn.execute("DELETE FROM custom_org_chart WHERE workspace_id = %s AND user_id = %s", (ws["id"], person))
            conn.commit()
            return self.send_json(200, {"removed": person, "reports_moved": moved})

    def reject_method(self):
        if self.read_body() is None:
            return
        self.send_json(405, {"error": "method not allowed"})

    do_PUT = do_PATCH = reject_method


def serve():
    for attempt in range(30):
        try:
            ensure_schema()
            break
        except psycopg.OperationalError as exc:
            log.warning("database not ready (%s); retrying", exc)
            time.sleep(2)
    else:
        raise SystemExit("could not reach Postgres")
    httpd = ThreadingHTTPServer(("0.0.0.0", PORT), Handler)
    log.info("org-api listening on :%d, plane=%s", PORT, PLANE_API_URL)
    httpd.serve_forever()


if __name__ == "__main__":
    serve()
