"""Invite first for the first account too: the instance setup.

Plane's instance is set up once, in God mode (/god-mode/): a form with first name, last name,
email, password and company that God mode shows until it is done. The form is posted to
POST /api/instances/admins/sign-up/, which creates the account, makes it the instance admin,
marks the instance set up and signs it in to God mode. That first account is the only one Plane
creates without an invitation (everybody else: signup.py).

The company rule: the first account, too, comes after an invitation. The proxy sends the form here:

  POST /org/api/setup/sign-up      was POST /api/instances/admins/sign-up/    (the form, as posted)
    - the first time an address is typed: an invitation goes to it (mail.py, the instance's own SMTP
      settings) with a link, nothing is saved in Plane, and the form comes back with
      ?setup_invitation=sent (static/god.js says so above the form);
    - while the link has not been opened in this browser: ?setup_invitation=waiting, nothing is sent
      again (whoever else types the address, with whatever password, gets the same answer);
    - once the link was opened in this browser (the cookie it sets), within VALID_DAYS: the form is
      handed on to Plane as it came, and Plane's answer (the redirect into God mode, with its session
      cookie) goes back as it is, with the cookie cleared;
    - when the email cannot be sent: ?setup_invitation=failed&reason=no_smtp|secret_key|smtp_error.
    Once the instance is set up, the form is Plane's again (it answers ADMIN_ALREADY_EXIST).
  GET  /org/api/setup/join?token=…  the link in the email: marks the invitation accepted, sets the cookie
                                    COOKIE (the token; HttpOnly, SameSite=Lax, until the link expires) and
                                    sends the person back to the form (?setup_invitation=accepted&email=…),
                                    or expired / unknown; once the instance is set up, to God mode's sign-in
  GET  /org/api/setup/state         for god.js: {"setup_done", "link_opened", "email", "valid_until"} of the
                                    link this browser opened, so that the form asks for the email alone
                                    until then and shows the rest (names, company, password) only after
  POST /org/api/setup/invite        {"email", "first_name"?, "last_name"?, "company"?}: send one (again);
                                    not within RESEND_AFTER_SECONDS of the last (429), not once set up (409)

Invitations are rows of custom_setup_invitation (schema.sql), valid for invitations.VALID_DAYS like a
workspace invitation; the names typed are kept on the row so the form is filled in again after the
link. The form comes back to /god-mode/ with email, first_name, last_name and company, which God
mode's own form reads, like Plane's own answers to it. Only the browser that opened the link gets the
form through: the password is set there, by the person who has the inbox, not by whoever knows the
address. After "Send it again" both links work: either, once opened, sets the cookie (both went to the
same address).
"""

import logging
import secrets
import smtplib
from datetime import datetime, timezone
from urllib.parse import parse_qs, urlencode, urlsplit

import invitations
import mail
import plane
from core import ApiError, Raw, as_text, route

log = logging.getLogger("org")
VALID_DAYS = invitations.VALID_DAYS
EXPIRES_AT = f"s.created_at + make_interval(days => {VALID_DAYS})"      # SQL, for a custom_setup_invitation row named s
RESEND_AFTER_SECONDS = 60
COOKIE = "plane_setup_invitation"          # set by the link, read by the form and /setup/state: the token of the link this browser opened
FORM = "/god-mode/"                        # where Plane's own answers to this form go (base_host(is_admin=True))
PLANE_SIGN_UP = "/api/instances/admins/sign-up/"
HANDED_ON = ("Cookie", "X-CSRFToken", "Referer", "Origin", "User-Agent", "X-Forwarded-For", "X-Forwarded-Proto", "Content-Type")
PASSED_BACK = ("Location", "Content-Type", "Set-Cookie")             # of Plane's answer
COLS = f"""s.id, s.email, s.token, s.first_name, s.last_name, s.company, s.created_at, s.accepted_at, s.used_at,
           {EXPIRES_AT} AS expires_at, {EXPIRES_AT} <= now() AS expired, now() - s.created_at AS age"""


def setup_done(conn):
    """Plane's own guard: an instance that is set up, or any instance admin."""
    row = conn.execute(
        """SELECT EXISTS (SELECT 1 FROM instances WHERE is_setup_done)
                  OR EXISTS (SELECT 1 FROM instance_admins WHERE deleted_at IS NULL) AS done""").fetchone()
    return bool(row["done"])


def latest(conn, email):
    return conn.execute(f"SELECT {COLS} FROM custom_setup_invitation s WHERE s.email = %s ORDER BY s.created_at DESC LIMIT 1",
                        (email,)).fetchone()


def accepted(conn, email, token):
    """The row of the link this browser opened (the cookie's token), for this address, while it is valid:
    only that browser gets the form through. After "Send it again" either link does (both went to the
    same address), whichever was opened here."""
    if not token:
        return None
    return conn.execute(f"""SELECT {COLS} FROM custom_setup_invitation s
                            WHERE s.email = %s AND s.token = %s AND s.accepted_at IS NOT NULL AND {EXPIRES_AT} > now()""",
                        (email, token)).fetchone()


def opened_here(conn, token):
    """The valid, opened row of the cookie's token, whatever the address (for /setup/state)."""
    if not token:
        return None
    return conn.execute(f"""SELECT {COLS} FROM custom_setup_invitation s
                            WHERE s.token = %s AND s.accepted_at IS NOT NULL AND {EXPIRES_AT} > now()""", (token,)).fetchone()


def names(source):
    """What the form said besides the email, to fill it in again: first_name, last_name, company."""
    return {key: as_text(source.get(field), field, limit=100)
            for key, field in (("first_name", "first_name"), ("last_name", "last_name"),
                               ("company", "company" if source.get("company") else "company_name"))}


def back(state, email=None, headers=(), **more):
    """Back to the form, with what god.js needs to say what happened and what the form fills in again."""
    params = {"setup_invitation": state, **({"email": email} if email else {})}
    params.update({k: v for k, v in more.items() if v})
    return Raw(302, [("Location", FORM + "?" + urlencode(params)), *headers])


def origin(ctx):
    proto = (ctx.headers.get("X-Forwarded-Proto") or "http").split(",")[0].strip() or "http"
    return f"{proto}://{ctx.host or 'localhost'}"


def cookie_token(ctx):
    """The token of the link this browser opened (COOKIE, set by join), or None."""
    for part in (ctx.cookie or "").split(";"):
        name, _, value = part.strip().partition("=")
        if name == COOKIE and value.strip('"'):
            return value.strip('"')
    return None


def set_cookie(ctx, token, seconds):
    """The Set-Cookie header for COOKIE: the token until the link expires, or cleared (token "", seconds 0)."""
    secure = "; Secure" if origin(ctx).startswith("https") else ""
    return ("Set-Cookie", f"{COOKIE}={token}; Path=/; Max-Age={max(0, int(seconds))}; HttpOnly; SameSite=Lax{secure}")


def send(ctx, email, first_name=None, last_name=None, company=None):
    """A new invitation: the email, then the row (nothing is kept when the email does not go out)."""
    token = secrets.token_urlsafe(32)
    site = origin(ctx)
    link = f"{site}/org/api/setup/join?token={token}"
    hello = f"Hello {first_name}," if first_name else "Hello,"
    text = (f"{hello}\n\nYou started setting up Plane at {site} with this address. To continue, open this link:\n\n{link}\n\n"
            f"The link is valid for {VALID_DAYS} days. Nothing has been saved yet; if you did not start this, ignore this email.\n\n"
            f"Plane at {ctx.host or site}\n")
    html = (f"<p>{hello}</p><p>You started setting up Plane at <b>{site}</b> with this address. To continue, open this link:</p>"
            f'<p><a href="{link}">{link}</a></p><p>The link is valid for {VALID_DAYS} days. Nothing has been saved yet; '
            f"if you did not start this, ignore this email.</p><p>Plane at {ctx.host or site}</p>")
    mail.send(ctx.conn, email, f"Your invitation to set up Plane at {ctx.host or site}", text, html)
    row = ctx.conn.execute(
        f"""INSERT INTO custom_setup_invitation AS s (email, token, first_name, last_name, company)
            VALUES (%s, %s, %s, %s, %s) RETURNING {COLS}""", (email, token, first_name, last_name, company)).fetchone()
    log.info("setup invitation sent to %s (valid until %s)", email, row["expires_at"].isoformat())
    return row


def hand_on(ctx):
    """The form, to Plane as it came (our cookie taken out); Plane's answer as it is. Returns (answer, status, location)."""
    headers = {name: ctx.headers.get(name) for name in HANDED_ON if ctx.headers.get(name)}
    if "Cookie" in headers:
        others = [c.strip() for c in headers["Cookie"].split(";") if c.strip() and not c.strip().startswith(COOKIE + "=")]
        if others:
            headers["Cookie"] = "; ".join(others)
        else:
            del headers["Cookie"]
    status, answered, body = plane.forward_raw(ctx.host, "POST", PLANE_SIGN_UP, ctx.raw, headers)
    passed = [(name, value) for name in PASSED_BACK for value in answered.get_all(name, [])]
    return Raw(status, passed, body), status, answered.get("Location") or ""


def form_of(ctx):
    ctype = (ctx.headers.get("Content-Type") or "").split(";")[0].strip().lower()
    if ctype != "application/x-www-form-urlencoded":
        raise ApiError(415, "The instance setup form is expected here (application/x-www-form-urlencoded)")
    return {k: v[0] for k, v in parse_qs(ctx.raw.decode("utf-8", "replace"), keep_blank_values=True).items()}


def sending(ctx, email, carry):
    """send(), with the two ways it fails turned into the form's `failed` answer."""
    try:
        return send(ctx, email, **carry), None
    except mail.NotConfigured as exc:
        log.error("setup invitation to %s not sent: %s", email, exc)
        return None, exc.reason
    except (smtplib.SMTPException, OSError) as exc:
        log.error("setup invitation to %s refused by the mail server: %s", email, exc)
        return None, "smtp_error"


@route("POST", "/setup/sign-up", write=True, auth=False, raw=True)
def sign_up(ctx):
    form = form_of(ctx)
    email = (form.get("email") or "").strip().lower()
    if not email or setup_done(ctx.conn):
        return hand_on(ctx)[0]                           # Plane's own answer: a field is missing, or set up already
    carry = names(form)
    opened = accepted(ctx.conn, email, cookie_token(ctx))
    if opened:
        answer, status, location = hand_on(ctx)          # the link was opened in this browser: Plane creates the account
        if status in (301, 302, 303) and "error_code" not in location:
            ctx.conn.execute("UPDATE custom_setup_invitation SET used_at = now() WHERE id = %s", (opened["id"],))
            answer.headers.append(set_cookie(ctx, "", 0))                # the cookie has served
            log.info("instance set up by %s after the setup invitation", email)
        elif status in (301, 302, 303):
            said = parse_qs(urlsplit(location).query).get("error_message", ["?"])[0]
            log.info("Plane refused the setup form of %s: %s (the invitation stays open)", email, said)
        else:
            log.warning("Plane answered the setup form of %s with %s, not a redirect (its CSRF check?)", email, status)
        return answer
    row = latest(ctx.conn, email)
    if row and not row["expired"]:                       # sent, link not opened in this browser (yet)
        return back("waiting", email, sent_at=row["created_at"].isoformat(), valid_until=row["expires_at"].isoformat(), **carry)
    made, failed = sending(ctx, email, carry)
    if failed:
        return back("failed", email, reason=failed, **carry)
    return back("sent", email, valid_until=made["expires_at"].isoformat(), **carry)


@route("GET", "/setup/join", auth=False)
def join(ctx):
    token = (ctx.query.get("token") or "").strip()
    row = ctx.conn.execute(f"SELECT {COLS} FROM custom_setup_invitation s WHERE s.token = %s", (token,)).fetchone() if token else None
    if not row:
        return back("unknown")
    if setup_done(ctx.conn):
        return Raw(302, [("Location", FORM)])            # set up already: God mode's sign-in
    carry = {"first_name": row["first_name"], "last_name": row["last_name"], "company": row["company"]}
    if row["expired"]:
        return back("expired", row["email"], expired_at=row["expires_at"].isoformat(), **carry)
    if not row["accepted_at"]:
        ctx.conn.execute("UPDATE custom_setup_invitation SET accepted_at = now() WHERE id = %s", (row["id"],))
        log.info("setup invitation accepted for %s", row["email"])
    seconds = (row["expires_at"] - datetime.now(timezone.utc)).total_seconds()
    return back("accepted", row["email"], headers=[set_cookie(ctx, row["token"], seconds)], **carry)


@route("GET", "/setup/state", auth=False)
def state(ctx):
    """For god.js: whether this browser opened a setup link that is still valid, and for which address."""
    if setup_done(ctx.conn):
        return {"setup_done": True, "link_opened": False, "email": None, "valid_until": None}
    row = opened_here(ctx.conn, cookie_token(ctx))
    return {"setup_done": False, "link_opened": bool(row), "email": row["email"] if row else None,
            "valid_until": row["expires_at"] if row else None}


@route("POST", "/setup/invite", write=True, auth=False)
def invite(ctx):
    if setup_done(ctx.conn):
        raise ApiError(409, "Plane is set up already: sign in to God mode instead")
    email = (as_text(ctx.body.get("email"), "email", required=True, limit=254) or "").lower()
    if "@" not in email or " " in email:
        raise ApiError(400, "That is not an email address")
    row = latest(ctx.conn, email)
    if row and not row["expired"] and row["age"].total_seconds() < RESEND_AFTER_SECONDS:
        raise ApiError(429, f"An invitation went to {email} a moment ago; look in the inbox (and the spam folder) first")
    made, failed = sending(ctx, email, names(ctx.body))
    if failed == "smtp_error":
        raise ApiError(502, f"The mail server refused the invitation to {email}; org-api's log has the reason", reason=failed)
    if failed:
        raise ApiError(503, "The instance cannot send email yet" if failed == "no_smtp"
                       else "org-api cannot read the mail password: its SECRET_KEY is not Plane's", reason=failed)
    return {"sent": True, "email": email, "valid_until": made["expires_at"]}
