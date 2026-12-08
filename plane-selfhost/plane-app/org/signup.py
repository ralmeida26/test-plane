"""Sign-up and sign-in by invitation, once the installation has its workspace.

Plane lets anybody create an account: on its sign-in and sign-up pages a person types an email
address, the page asks POST /auth/email-check/ whether the address has an account, and then shows
the password step: to sign up for a new address, to sign in for one that has an account. With one
workspace per installation (workspaces.py) neither is of any use to somebody who is not in a
workspace and was not invited to one: there is nothing to join and nothing can be created, which
the person only finds out after the password step.

So the proxy (Caddyfile) sends the email step here. Plane's answer is passed on as it is, except
on an installation that has reached its workspace limit, for an address that is in no workspace
and has no invitation waiting. That is refused, in the shape of Plane's own "sign-up disabled"
error (error_code 5015) so that Plane's page stays on the email step and shows its banner, and
with the reason in `error`, which apps.js writes into that banner:

  a new address
    - nobody invited it;
    - it was invited, but more than 7 days ago (invitations.py), so the invitation cannot be
      accepted any more.
  an address that has an account
    - the account is in no workspace and nobody invited it;
    - it was a member and has been removed from the workspace;
    - its invitation is older than 7 days.

(Plane's "user account deactivated" error would fit the second group better, but its banner reads
"Please contact <the address just typed>".)

  POST /org/api/signup/email-check      was POST /auth/email-check/     {"email"}

Left to Plane: an account that is a member of a workspace or an instance admin, an address with an
invitation that can still be accepted (new or not: an account has to sign in to accept it), a
caller who is signed in (the profile page asks the same question before an email change), and an
installation below its workspace limit (the first workspace has to be created by somebody).
Plane's sign-up and sign-in requests themselves (POST /auth/sign-up/, /auth/sign-in/, form posts)
are not looked at: Plane's pages cannot send them without passing the email step.
"""

import invitations
import plane
import workspaces
from core import ApiError, route

SIGNUP_DISABLED = 5015          # Plane's AUTHENTICATION_ERROR_CODES["SIGNUP_DISABLED"]: its page shows a banner for it
HANDED_ON = ("Cookie", "X-CSRFToken", "Referer", "Origin", "User-Agent", "X-Forwarded-For", "X-Forwarded-Proto")


def account(conn, email):
    """The account of an address: is it in a workspace, was it removed from one, is it an instance admin."""
    return conn.execute(
        """SELECT EXISTS (SELECT 1 FROM workspace_members wm JOIN workspaces w ON w.id = wm.workspace_id AND w.deleted_at IS NULL
                           WHERE wm.member_id = u.id AND wm.is_active AND wm.deleted_at IS NULL) AS member,
                  EXISTS (SELECT 1 FROM workspace_members wm JOIN workspaces w ON w.id = wm.workspace_id AND w.deleted_at IS NULL
                           WHERE wm.member_id = u.id AND NOT wm.is_active AND wm.deleted_at IS NULL) AS removed,
                  EXISTS (SELECT 1 FROM instance_admins ia WHERE ia.user_id = u.id AND ia.deleted_at IS NULL) AS instance_admin
             FROM users u WHERE u.email = %s""", (email,)).fetchone()


def refusal(conn, email, who=None):
    """Why this address goes no further than the email step: (reason_code, sentence), or None when
    an invitation is waiting for it. `who` is its account (account()), None for a new address."""
    row = conn.execute(
        f"""SELECT count(*) AS invited, count(*) FILTER (WHERE {invitations.EXPIRES_AT} > now()) AS live,
                   max({invitations.EXPIRES_AT}) AS expired_at
              FROM workspace_member_invites i JOIN workspaces w ON w.id = i.workspace_id AND w.deleted_at IS NULL
             WHERE i.email = %s AND i.deleted_at IS NULL""", (email,)).fetchone()
    if row["live"]:
        return None
    if row["invited"]:
        day = row["expired_at"]
        return ("INVITATION_EXPIRED",
                f"The invitation for {email} expired on {day.day} {day:%B %Y}. Invitations are valid for "
                f"{invitations.VALID_DAYS} days; ask an admin of the workspace to send it again.")
    if who and who["removed"]:
        return ("NOT_A_MEMBER_ANY_MORE",
                f"{email} is no longer a member of the workspace. To come back, ask one of its admins to invite this address again.")
    if who:
        return ("NOT_A_MEMBER",
                f"{email} has an account, but it is not a member of the workspace and has not been invited. "
                "Ask an admin of the workspace to invite this address.")
    return ("INVITATION_REQUIRED",
            f"{email} has not been invited. New accounts are created by invitation only: "
            "ask an admin of the workspace to invite this address, then sign up with it.")


def signed_in(ctx, headers):
    """Plane knows the caller's session. Asked only when there is a session cookie."""
    if not plane.session_cookie(ctx.cookie):
        return False
    status, _ = plane.forward(ctx.host, "GET", "/api/users/me/", None, {"Cookie": headers["Cookie"]})
    return status == 200


@route("POST", "/signup/email-check", write=True, auth=False)
def email_check(ctx):
    """Plane's question "does this address have an account?", refused for an address that is in no
    workspace and was not invited to one."""
    headers = {name: ctx.headers.get(name) for name in HANDED_ON if ctx.headers and ctx.headers.get(name)}
    status, payload = plane.forward(ctx.host, "POST", "/auth/email-check/", ctx.body, headers)
    if status != 200 or not isinstance(payload, dict) or payload.get("existing") not in (True, False):
        return status, payload                              # Plane's own refusal (throttled, not an address)
    if not workspaces.reached(ctx.conn)[0] or signed_in(ctx, headers):
        return status, payload
    email = str(ctx.body.get("email") or "").lower().strip()         # as Plane normalises it
    who = account(ctx.conn, email) if payload["existing"] else None
    if payload["existing"] and (not who or who["member"] or who["instance_admin"]):
        return status, payload                              # somebody who is in a workspace signs in
    why = refusal(ctx.conn, email, who)
    if not why:
        return status, payload                              # an invitation is waiting: sign up, or sign in to accept it
    raise ApiError(400, why[1], error_code=SIGNUP_DISABLED, error_message="SIGNUP_DISABLED", reason_code=why[0],
                   payload={"email": email})
