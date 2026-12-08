"""Workspace members: what a workspace admin may not do to the instance admin.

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
"""

from urllib.parse import quote

import plane
from core import ApiError, as_uuid, route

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
