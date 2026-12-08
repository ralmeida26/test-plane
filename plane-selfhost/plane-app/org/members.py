"""Workspace members: what may not be done to the instance admin's place in a workspace.

Plane lets any workspace admin change the role of any other member of the workspace and remove
them, the instance admin (the account that set the instance up, /god-mode/) included: a second
admin can turn the instance admin into a guest or put them out of the workspace. And like any
member the instance admin can leave it. The company rules:

  - nobody else changes the workspace role of an instance admin;
  - an instance admin cannot be removed from a workspace;
  - an instance admin cannot leave a workspace.

Every other member is as Plane has it: another workspace admin can leave and can be removed.
Plane has no setting for any of this, so the proxy (Caddyfile) sends Plane's three requests here
instead of to Plane. This module checks them and then hands the request on to Plane as it came, so
Plane still decides everything else (who may change roles or remove members at all, the last admin
of a workspace, the only admin of a project, its own messages). A change Plane makes is written to
the audit log (planelog.py).

  PATCH  /org/api/members/role?workspace=<slug>&member=<id>     was PATCH  /api/workspaces/<slug>/members/<id>/
                                                                (the role select on Plane's Members settings page)
  DELETE /org/api/members/remove?workspace=<slug>&member=<id>   was DELETE /api/workspaces/<slug>/members/<id>/
                                                                ("Remove" in a member's row menu on that page)
  POST   /org/api/members/leave?workspace=<slug>                was POST   /api/workspaces/<slug>/members/leave/
                                                                ("Leave" in the caller's own row menu)
  GET    /org/api/members/protected?workspace=<slug>            the instance admins among the workspace's members, for
                                                                apps.js, which disables their role select and hides their row menu

<id> is Plane's workspace_members.id, as in Plane's own address. Project roles and an account
that is deactivated altogether are not looked at here: they stay Plane's.
"""

from urllib.parse import quote

import plane
import planelog
from core import ApiError, as_uuid, route

ROLE_LOCKED = "This member is the instance admin. The instance admin's role in a workspace cannot be changed."
REMOVE_LOCKED = "This member is the instance admin. The instance admin cannot be removed from a workspace."
LEAVE_LOCKED = "You are the instance admin. The instance admin cannot leave a workspace."
INSTANCE_ADMIN = "EXISTS (SELECT 1 FROM instance_admins ia WHERE ia.user_id = {user} AND ia.deleted_at IS NULL)"


def target_member(ctx):
    """The membership a request is about, by primary key: (its id, whose it is and whether that
    user is an instance admin, or None when it is not a membership of this workspace)."""
    member_id = as_uuid(ctx.query.get("member"), "member", required=True)
    return member_id, ctx.conn.execute(
        f"""SELECT wm.member_id, {INSTANCE_ADMIN.format(user="wm.member_id")} AS instance_admin
              FROM workspace_members wm
             WHERE wm.id = %s AND wm.workspace_id = %s AND wm.deleted_at IS NULL""", (member_id, ctx.ws_id)).fetchone()


def hand_on(ctx, method, path, body=None):
    """To Plane as it came; what it changes in the workspace's members goes to the audit log (planelog.py)."""
    sid = plane.session_cookie(ctx.cookie)
    if not sid:
        raise ApiError(401, "Your Plane session has ended; sign in again")
    target = f"/api/workspaces/{quote(ctx.ws['slug'], safe='')}/members/{path}/"
    return planelog.workspace(ctx, ctx.ws_id, lambda: plane.forward(ctx.host, method, target, body, {"Cookie": f"session-id={sid}"}))


@route("PATCH", "/members/role", write=True)
def change_role(ctx):
    """{"role": 5 | 15 | 20} for one member of the workspace."""
    member_id, target = target_member(ctx)
    # Somebody else's membership, and that somebody is an instance admin: refused whatever the body
    # asks for. (Their own role is Plane's to refuse: "You cannot update your own role". A member
    # that does not exist is Plane's 404.)
    if target and target["instance_admin"] and target["member_id"] != ctx.user_id:
        raise ApiError(400, ROLE_LOCKED, error_code="INSTANCE_ADMIN_ROLE_LOCKED")
    return hand_on(ctx, "PATCH", member_id, ctx.body)


@route("DELETE", "/members/remove", write=True)
def remove(ctx):
    """One member of the workspace is put out of it by somebody else."""
    member_id, target = target_member(ctx)
    # (Their own membership is Plane's to refuse: "You cannot remove yourself from the workspace.
    # Please use leave workspace"; leaving is refused below.)
    if target and target["instance_admin"] and target["member_id"] != ctx.user_id:
        raise ApiError(400, REMOVE_LOCKED, error_code="INSTANCE_ADMIN_CANNOT_BE_REMOVED")
    return hand_on(ctx, "DELETE", member_id)


@route("POST", "/members/leave", write=True)
def leave(ctx):
    """The caller leaves the workspace."""
    if ctx.conn.execute(f"SELECT {INSTANCE_ADMIN.format(user='%s')} AS yes", (ctx.user_id,)).fetchone()["yes"]:
        raise ApiError(400, LEAVE_LOCKED, error_code="INSTANCE_ADMIN_CANNOT_LEAVE")
    return hand_on(ctx, "POST", "leave", ctx.body or None)


@route("GET", "/members/protected")
def protected(ctx):
    """The active members of the workspace who are instance admins: {"members": [{member_id,
    user_id}]}. The page disables the role select and hides the row menu (Remove, Leave) of each, so
    nobody is offered what the requests above refuse. A workspace admin sees those controls on
    every row; anybody else only has "Leave" on their own row, so they are told about themselves only."""
    rows = ctx.conn.execute(
        f"""SELECT wm.id AS member_id, wm.member_id AS user_id
              FROM workspace_members wm
             WHERE wm.workspace_id = %s AND wm.is_active AND wm.deleted_at IS NULL
               AND (%s OR wm.member_id = %s)
               AND {INSTANCE_ADMIN.format(user="wm.member_id")}
             ORDER BY wm.created_at, wm.id""", (ctx.ws_id, ctx.is_admin, ctx.user_id)).fetchall()
    return {"members": rows}
