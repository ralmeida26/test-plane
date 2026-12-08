"""Workspace members: what a workspace admin may not do to the instance admin, and sending an
invitation again.

Plane lets any workspace admin change the role of any other member of the workspace, the instance
admin (the account that set the instance up, /god-mode/) included: a second admin can turn the
instance admin into a member or a guest of the workspace. The company rule: nobody else changes the
workspace role of an instance admin. Plane has no setting for that, so the proxy (Caddyfile) sends
Plane's role-changing request here instead of to Plane. This module checks it and then hands the
request on to Plane as it came, so Plane still decides everything else (who may change roles at
all, which roles exist, its own messages).

  PATCH /org/api/members/role?workspace=<slug>&member=<id>   was PATCH /api/workspaces/<slug>/members/<id>/
                                                             (the role select on Plane's Members settings page)
  GET   /org/api/members/protected?workspace=<slug>          the instance admins among the workspace's members, for
                                                             apps.js, which disables their role select on that page

<id> is Plane's workspace_members.id, as in Plane's own address. Removing a member (DELETE on the
same address) and project roles are not looked at here: they stay Plane's.

Plane can invite somebody and withdraw an invitation, but it cannot send one again: inviting an
address that already has a pending invitation answers "Emails sent successfully" and sends nothing.

  POST  /org/api/members/invitations/resend?workspace=<slug>   {"email"}: the "Resend invite" button apps.js adds to
                                                             each pending invitation on Plane's Members settings page

It does what an admin would do by hand, through Plane's own API and as the caller: withdraw the
pending invitation, then invite the same address with the same role. Plane writes the new
invitation and queues the email, so the link in the earlier email stops working and the new
invitation has a new id.
"""

from urllib.parse import quote

import plane
from core import ApiError, as_text, as_uuid, route

ROLE_LOCKED = "This member is the instance admin. The instance admin's role in a workspace cannot be changed."


@route("PATCH", "/members/role", write=True)
def change_role(ctx):
    """{"role": 5 | 15 | 20} for one member of the workspace."""
    member_id = as_uuid(ctx.query.get("member"), "member", required=True)
    # One lookup by primary key: whose membership this is, and whether that user is an instance admin.
    target = ctx.conn.execute(
        """SELECT wm.member_id,
                  EXISTS (SELECT 1 FROM instance_admins ia WHERE ia.user_id = wm.member_id AND ia.deleted_at IS NULL) AS instance_admin
             FROM workspace_members wm
            WHERE wm.id = %s AND wm.workspace_id = %s AND wm.deleted_at IS NULL""", (member_id, ctx.ws_id)).fetchone()
    # Somebody else's membership, and that somebody is an instance admin: refused whatever the body
    # asks for. (Their own role is Plane's to refuse: "You cannot update your own role". A member
    # that does not exist is Plane's 404.)
    if target and target["instance_admin"] and target["member_id"] != ctx.user_id:
        raise ApiError(400, ROLE_LOCKED, error_code="INSTANCE_ADMIN_ROLE_LOCKED")
    sid = plane.session_cookie(ctx.cookie)
    if not sid:
        raise ApiError(401, "Your Plane session has ended; sign in again")
    return plane.forward(ctx.host, "PATCH", f"/api/workspaces/{quote(ctx.ws['slug'], safe='')}/members/{member_id}/",
                         ctx.body, {"Cookie": f"session-id={sid}"})


@route("GET", "/members/protected")
def protected(ctx):
    """The active members of the workspace who are instance admins: {"members": [{member_id,
    user_id}]}. The page disables the role select of each, so nobody is offered a change the
    request above refuses. Only workspace admins see role selects, so everybody else gets an
    empty list."""
    if not ctx.is_admin:
        return {"members": []}
    rows = ctx.conn.execute(
        """SELECT wm.id AS member_id, wm.member_id AS user_id
             FROM workspace_members wm
            WHERE wm.workspace_id = %s AND wm.is_active AND wm.deleted_at IS NULL
              AND EXISTS (SELECT 1 FROM instance_admins ia WHERE ia.user_id = wm.member_id AND ia.deleted_at IS NULL)
            ORDER BY wm.created_at, wm.id""", (ctx.ws_id,)).fetchall()
    return {"members": rows}


@route("POST", "/members/invitations/resend", write=True)
def resend_invitation(ctx):
    """{"email": the address of a pending invitation of this workspace}."""
    if not ctx.is_admin:
        raise ApiError(403, "Only a workspace admin can send an invitation again")
    given = as_text(ctx.body.get("email"), "email", required=True)
    email = given.lower()                  # how Plane's page stores it; `given` covers one made through Plane's public API
    # Both lookups are by Plane's own unique indexes: (email, workspace_id) of the live invitations,
    # users.email, and (workspace_id, member_id) of the live memberships.
    invitation = ctx.conn.execute(
        """SELECT i.id, i.email, i.role,
                  EXISTS (SELECT 1 FROM users u JOIN workspace_members wm ON wm.member_id = u.id
                           WHERE u.email = lower(i.email) AND wm.workspace_id = i.workspace_id
                             AND wm.is_active AND wm.deleted_at IS NULL) AS already_member
             FROM workspace_member_invites i
            WHERE i.workspace_id = %s AND i.email IN (%s, %s) AND i.deleted_at IS NULL
            ORDER BY i.created_at DESC LIMIT 1""", (ctx.ws_id, email, given)).fetchone()
    if not invitation:
        raise ApiError(404, f"There is no pending invitation for {email} in this workspace", error_code="INVITATION_NOT_FOUND")
    if invitation["already_member"]:
        # Plane would refuse the new invitation ("Some users are already member of workspace"),
        # and the old one would be gone by then.
        raise ApiError(400, f"{invitation['email']} is already a member of this workspace; remove the invitation instead",
                       error_code="ALREADY_A_MEMBER")
    base = f"/api/workspaces/{quote(ctx.ws['slug'], safe='')}/invitations/"
    plane.as_user(ctx, "DELETE", f"{base}{invitation['id']}/")
    try:
        plane.as_user(ctx, "POST", base, {"emails": [{"email": invitation["email"], "role": invitation["role"]}]})
    except ApiError as exc:
        raise ApiError(exc.code, f"The earlier invitation to {invitation['email']} was withdrawn, but the new one was not sent "
                                 f"({exc.message}). Invite {invitation['email']} again with Add member.",
                       error_code="INVITATION_WITHDRAWN_NOT_SENT")
    # Plane answers 200 even when it wrote nothing, so look for the invitation it should have made.
    fresh = ctx.conn.execute(
        "SELECT id, email, role FROM workspace_member_invites WHERE workspace_id = %s AND email = %s AND deleted_at IS NULL AND id <> %s",
        (ctx.ws_id, invitation["email"].strip().lower(), invitation["id"])).fetchone()
    if not fresh:
        raise ApiError(502, f"The earlier invitation to {invitation['email']} was withdrawn, but Plane did not make a new one. "
                            f"Invite {invitation['email']} again with Add member.", error_code="INVITATION_WITHDRAWN_NOT_SENT")
    return {"invitation": fresh, "message": f"A new invitation was sent to {fresh['email']}. The link in the earlier email no longer works."}
