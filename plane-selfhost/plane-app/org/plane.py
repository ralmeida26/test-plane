"""Calls from org-api to Plane's own API.

Two ways in, and which one is used decides whose name Plane's history shows:

  as_user(ctx, ...)      Plane's session API (/api/...), with the caller's own session cookie, so
                         the work item's activity shows the real person. Used for everything a
                         signed-in person does on a custom page.
  as_system(conn, ...)   Plane's public API (/api/v1/...), with the API key of the workspace's
                         system bot user (created by bootstrap_system.py). Used for what nobody
                         clicked: the next task in a chain, recurring tasks, escalation, intake
                         from another system. Plane allows 60 calls a minute per key, so calls are
                         paced here and retried when Plane answers 429.

Plane checks less than the business rules ask for (it accepts several assignees, an assignee who is
not a project member is silently dropped, start date after deadline is only refused when both are
sent together), so the callers in tasks.py check before they call.
"""

import json
import logging
import os
import re
import threading
import time
from urllib import error as urlerror
from urllib import request as urlrequest

from core import ApiError

PLANE_API_URL = os.environ.get("PLANE_API_URL", "http://api:8000").rstrip("/")
BOT_CALLS_PER_MINUTE = 50          # Plane's limit is 60 per key; leave room
log = logging.getLogger("org")


def _call(method, path, headers, body=None, timeout=20):
    data = json.dumps(body).encode("utf-8") if body is not None else None
    headers = {"Accept": "application/json", **({"Content-Type": "application/json"} if data is not None else {}), **headers}
    req = urlrequest.Request(PLANE_API_URL + path, data=data, method=method, headers=headers)
    try:
        with urlrequest.urlopen(req, timeout=timeout) as resp:
            raw = resp.read()
            return resp.status, (json.loads(raw) if raw else None), resp.headers
    except urlerror.HTTPError as exc:
        raw = exc.read()
        try:
            payload = json.loads(raw) if raw else None
        except ValueError:
            payload = raw.decode("utf-8", "replace")[:300]
        return exc.code, payload, exc.headers
    except (urlerror.URLError, TimeoutError, OSError) as exc:
        raise ApiError(502, f"Plane is not reachable: {exc}")


def _message(payload):
    """The readable part of a Plane error body."""
    if isinstance(payload, dict):
        for key in ("error", "detail", "message"):
            if payload.get(key):
                return str(payload[key])[:300]
        return "; ".join(f"{k}: {v if not isinstance(v, list) else ', '.join(map(str, v))}" for k, v in payload.items())[:300]
    return str(payload)[:300] if payload else "no details"


# --------------------------------------------------------------------------- as the caller

SESSION_COOKIE = "session-id"                # the web app's session
ADMIN_SESSION_COOKIE = "admin-session-id"    # God mode's session (an hour): Plane reads it for every /api/instances/… request


def session_cookie(cookie_header, name=SESSION_COOKIE):
    m = re.search(r"(?:^|;\s*)" + re.escape(name) + r"=([^;]+)", cookie_header or "")
    return m.group(1) if m else None


def admin_session_cookie(cookie_header):
    """God mode's session cookie. Plane's session middleware takes admin-session-id for every path with
    "instances" in it and session-id for everything else, so a God mode request that carries only the
    web app's cookie is anonymous to Plane, and the other way round."""
    return session_cookie(cookie_header, ADMIN_SESSION_COOKIE)


def as_user(ctx, method, path, body=None, ok=(200, 201, 204)):
    """Plane's session API as the signed-in caller. Only the session cookie and the Host header
    are forwarded (no Origin), which is what Plane's own web app relies on behind the proxy."""
    sid = session_cookie(ctx.cookie)
    if not sid:
        raise ApiError(401, "Your Plane session has ended; sign in again")
    headers = {"Cookie": f"session-id={sid}"}
    if ctx.host:
        headers["Host"] = ctx.host
    status, payload, _ = _call(method, path, headers, body)
    if status not in ok:
        if status in (401, 403):
            raise ApiError(403, f"Plane refused this for your account: {_message(payload)}")
        raise ApiError(400 if status == 400 else 502, f"Plane answered {status}: {_message(payload)}")
    return payload


def forward(host, method, path, body, headers):
    """Hand a request on to Plane and give back (status, payload) exactly as Plane answered. For
    the Plane endpoints org-api stands in front of (members.py): the caller there is Plane's own
    web app or an API client, so Plane's status and wording reach it unchanged. `headers` carries
    what identifies the caller to Plane (the session cookie or the API key)."""
    status, payload, _ = _call(method, path, {**headers, **({"Host": host} if host else {})}, body)
    return status, payload


class _NoRedirect(urlrequest.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None                        # a redirect is an answer to hand back, not to follow


_raw_opener = urlrequest.build_opener(_NoRedirect)


def forward_raw(host, method, path, data, headers, timeout=20):
    """Hand a request on to Plane as it came (a form post, `data` its bytes) and give back
    (status, headers, body) as Plane answered, a redirect included: setup.py passes God mode's
    setup form through, and Plane's redirect into God mode with its session cookie comes back."""
    req = urlrequest.Request(PLANE_API_URL + path, data=data, method=method, headers={**headers, **({"Host": host} if host else {})})
    try:
        with _raw_opener.open(req, timeout=timeout) as resp:
            return resp.status, resp.headers, resp.read()
    except urlerror.HTTPError as exc:
        return exc.code, exc.headers, exc.read()
    except (urlerror.URLError, TimeoutError, OSError) as exc:
        raise ApiError(502, f"Plane is not reachable: {exc}")


# --------------------------------------------------------------------------- as the system bot

_bot_lock = threading.Lock()
_bot_calls = {}                    # token -> [timestamps of the last minute]


def system_user(conn, workspace_id):
    """The workspace's system bot: {user_id, token} or None when bootstrap_system.py has not run."""
    return conn.execute(
        """SELECT u.id AS user_id, t.token
             FROM users u JOIN api_tokens t ON t.user_id = u.id
            WHERE u.is_bot AND u.username = %s AND t.workspace_id = %s AND t.label = 'org-api'
              AND t.is_active AND t.deleted_at IS NULL AND (t.expired_at IS NULL OR t.expired_at > now())
            ORDER BY t.created_at LIMIT 1""", (f"system_bot_{workspace_id}", workspace_id)).fetchone()


def _pace(token):
    while True:
        with _bot_lock:
            now = time.time()
            calls = [t for t in _bot_calls.get(token, []) if now - t < 60]
            if len(calls) < BOT_CALLS_PER_MINUTE:
                calls.append(now)
                _bot_calls[token] = calls
                return
            wait = 60 - (now - calls[0]) + 0.1
        time.sleep(min(wait, 5))


def as_system(conn, workspace, method, path, body=None, ok=(200, 201, 204), allow=()):
    """Plane's public API as the system bot. `path` is what follows /api/v1/workspaces/<slug>.
    Statuses in `allow` are returned as (status, payload) instead of raising (409 = already there)."""
    bot = system_user(conn, workspace["id"])
    if not bot:
        raise ApiError(503, "The system user of this workspace is not set up yet (run plane-app/org/setup-system.sh)")
    full = f"/api/v1/workspaces/{workspace['slug']}{path}"
    for attempt in range(4):
        _pace(bot["token"])
        status, payload, headers = _call(method, full, {"X-Api-Key": bot["token"]}, body)
        if status == 429 and attempt < 3:
            try:
                wait = float(headers.get("Retry-After") or 5)
            except ValueError:
                wait = 5
            log.warning("Plane rate limit on %s %s; waiting %.0fs", method, path, wait)
            time.sleep(min(max(wait, 1), 30))
            continue
        break
    if status in allow:
        return status, payload
    if status not in ok:
        raise ApiError(502, f"Plane answered {status} to the system user: {_message(payload)}")
    return (status, payload) if allow else payload
