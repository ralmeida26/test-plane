"""Tests for members.py: nobody else changes the workspace role of an instance admin and the page is
told who they are (MemberRoles), and an invitation can be sent again (ResendInvitation). Run against
the real database, in a throw-away workspace with its own users inside a transaction that is rolled
back. Plane itself is not called: plane.forward and plane.as_user are replaced, and what would have
been handed on to Plane is looked at instead."""

import json
import unittest
import uuid
from unittest import mock

import core
import members
from core import ApiError, Ctx, dumps
from test_orgchart_db import DB_READY, USER_DEFAULTS

ADMIN, MEMBER, GUEST = 20, 15, 5
PLANE_OK = (200, {"role": "as Plane answered"})
LOCKED = "This member is the instance admin. The instance admin's role in a workspace cannot be changed."


@unittest.skipUnless(DB_READY, "no database with the role-map tables reachable")
class WorkspaceCase(unittest.TestCase):
    """A workspace with two admins (root is also the instance admin) and a member."""

    def setUp(self):
        self.conn = core.connect()
        self.tag = uuid.uuid4().hex[:10]
        instance = self.conn.execute("SELECT id FROM instances LIMIT 1").fetchone()
        if not instance:
            self.conn.close()
            self.skipTest("Plane has not registered its instance yet")
        self.instance_id = instance["id"]
        self.users, self.rows = {}, {}
        for name in ("root", "admin", "member"):
            self.user(name)
        self.ws = self.workspace("test")
        self.join("root", ADMIN)
        self.join("admin", ADMIN)
        self.join("member", MEMBER)
        self.instance_admin("root")

    def tearDown(self):
        self.conn.rollback()
        self.conn.close()

    # ---- fixtures ------------------------------------------------------------------------
    def user(self, name):
        row = {**USER_DEFAULTS, "id": uuid.uuid4(), "username": f"{name}-{self.tag}", "email": f"{name}.{self.tag}@example.invalid",
               "first_name": name, "last_name": "Test", "display_name": name}
        cols = list(row)
        self.conn.execute(
            f"INSERT INTO users ({', '.join(cols)}, date_joined, created_at, updated_at) "
            f"VALUES ({', '.join(['%s'] * len(cols))}, now(), now(), now())", list(row.values()))
        self.users[name] = row["id"]

    def workspace(self, label):
        self.conn.execute(
            """INSERT INTO workspaces (id, name, slug, owner_id, timezone, background_color, created_at, updated_at)
               VALUES (%s, %s, %s, %s, 'UTC', '#000000', now(), now())""",
            (uuid.uuid4(), f"{label} {self.tag}", f"{label}-{self.tag}", self.users["admin"]))
        return core.workspace_by_slug(self.conn, f"{label}-{self.tag}")

    def join(self, name, role, ws=None, active=True):
        row_id = uuid.uuid4()
        self.conn.execute(
            """INSERT INTO workspace_members (id, role, member_id, workspace_id, view_props, default_props, issue_props, is_active,
                                              explored_features, getting_started_checklist, tips, created_at, updated_at)
               VALUES (%s, %s, %s, %s, '{}', '{}', '{}', %s, '{}', '{}', '{}', now(), now())""",
            (row_id, role, self.users[name], (ws or self.ws)["id"], active))
        if ws is None:
            self.rows[name] = row_id
        return row_id

    def instance_admin(self, name, deleted="NULL"):
        self.conn.execute(
            f"""INSERT INTO instance_admins (id, role, is_verified, instance_id, user_id, deleted_at, created_at, updated_at)
                VALUES (%s, 20, true, %s, %s, {deleted}, now(), now())""", (uuid.uuid4(), self.instance_id, self.users[name]))

    def set_role(self, name, role):
        self.conn.execute("UPDATE workspace_members SET role = %s WHERE id = %s", (role, self.rows[name]))

    # ---- calling an endpoint the way server.py does ----------------------------------------
    def ctx_for(self, who, method, path, query, body=None, cookie="session-id=abc123"):
        for m, regex, handler, flags in core.ROUTES:
            if m == method and regex.match("/org/api" + path):
                break
        else:
            self.fail(f"no route for {method} {path}")
        self.assertIs(flags["auth"], True)                  # a session and membership of the workspace are needed
        caller = core.membership(self.conn, self.ws["id"], self.users[who])
        return handler, Ctx(self.conn, {"id": str(self.users[who])}, self.ws, caller["role"], {"workspace": self.ws["slug"], **query},
                            body or {}, {}, cookie=cookie, host="plane.test")



class MemberRoles(WorkspaceCase):
    def change(self, who, target, body, cookie="session-id=abc123", member=None):
        member = member if member is not None else str(self.rows[target])
        handler, ctx = self.ctx_for(who, "PATCH", "/members/role", {"member": member}, body, cookie)
        with mock.patch.object(members.plane, "forward", return_value=PLANE_OK) as forward:
            try:
                return handler(ctx), forward
            except ApiError as exc:
                return exc, forward

    def handed_on(self, who, target, body):
        result, forward = self.change(who, target, body)
        self.assertEqual(result, PLANE_OK, body)            # Plane's status and body, unchanged
        forward.assert_called_once_with("plane.test", "PATCH", f"/api/workspaces/{self.ws['slug']}/members/{self.rows[target]}/",
                                        body, {"Cookie": "session-id=abc123"})

    def refused(self, who, target, body):
        result, forward = self.change(who, target, body)
        self.assertIsInstance(result, ApiError, body)
        self.assertEqual((result.code, result.message, result.extra), (400, LOCKED, {"error_code": "INSTANCE_ADMIN_ROLE_LOCKED"}), body)
        forward.assert_not_called()                         # Plane never sees the request

    def protected(self, who):
        handler, ctx = self.ctx_for(who, "GET", "/members/protected", {})
        return json.loads(dumps(handler(ctx)))["members"]

    # ---- the rule --------------------------------------------------------------------------
    def test_another_admin_cannot_lower_the_instance_admin(self):
        self.refused("admin", "root", {"role": MEMBER})
        self.refused("admin", "root", {"role": GUEST})
        self.refused("admin", "root", {"role": "15"})

    def test_nor_raise_them_or_send_the_role_they_have(self):
        self.refused("admin", "root", {"role": ADMIN})
        self.set_role("root", MEMBER)                       # an instance admin who is a member of this workspace
        self.refused("admin", "root", {"role": ADMIN})
        self.refused("admin", "root", {"role": MEMBER})
        self.refused("admin", "root", {"role": GUEST})

    def test_whatever_the_body_says(self):
        for body in ({}, {"role": None}, {"role": "member"}, {"is_active": False}, {"role": ADMIN, "workspace": "x"}):
            self.refused("admin", "root", body)

    def test_other_members_are_plane_s_business(self):
        self.handed_on("admin", "member", {"role": GUEST})
        self.handed_on("root", "admin", {"role": MEMBER})   # the instance admin changes another admin
        self.handed_on("admin", "member", {})               # Plane answers "Only the role of a workspace member can be updated"

    def test_the_instance_admin_s_own_role_is_left_to_plane(self):
        self.handed_on("root", "root", {"role": MEMBER})    # Plane answers "You cannot update your own role"

    def test_a_removed_instance_admin_is_an_ordinary_member(self):
        self.user("former")
        self.join("former", ADMIN)
        self.instance_admin("former", deleted="now()")
        self.handed_on("admin", "former", {"role": GUEST})

    def test_the_member_is_looked_up_in_this_workspace(self):
        elsewhere = self.join("root", ADMIN, ws=self.workspace("other"))   # the instance admin's membership of another workspace
        result, forward = self.change("admin", "root", {"role": GUEST}, member=str(elsewhere))
        self.assertEqual(result, PLANE_OK)                  # not a member row of this workspace: Plane answers 404
        self.assertEqual(forward.call_args.args[2], f"/api/workspaces/{self.ws['slug']}/members/{elsewhere}/")

    def test_the_member_id_must_be_a_uuid(self):
        for member in ("", "leave", "1 OR 1=1", "abc/../def"):
            result, forward = self.change("admin", "root", {"role": GUEST}, member=member)
            self.assertEqual(result.code, 400, member)
            forward.assert_not_called()

    def test_an_id_in_another_spelling_is_the_same_member(self):
        result, forward = self.change("admin", "root", {"role": GUEST}, member=str(self.rows["root"]).upper())
        self.assertEqual((result.code, result.message), (400, LOCKED))
        spelled = str(self.rows["member"]).upper().replace("-", "")
        result, forward = self.change("admin", "member", {"role": GUEST}, member=spelled)
        self.assertEqual(forward.call_args.args[2], f"/api/workspaces/{self.ws['slug']}/members/{self.rows['member']}/")

    def test_without_a_session_cookie_nothing_is_handed_on(self):
        result, forward = self.change("admin", "member", {"role": GUEST}, cookie="csrftoken=x")
        self.assertEqual(result.code, 401)
        forward.assert_not_called()

    # ---- who the page disables -------------------------------------------------------------
    def test_an_admin_is_told_who_the_instance_admins_are(self):
        expected = [{"member_id": str(self.rows["root"]), "user_id": str(self.users["root"])}]
        self.assertEqual(self.protected("admin"), expected)
        self.assertEqual(self.protected("root"), expected)
        self.set_role("root", GUEST)                        # whatever role they have here
        self.assertEqual(self.protected("admin"), expected)

    def test_someone_who_is_not_an_admin_is_told_nothing(self):
        self.assertEqual(self.protected("member"), [])

    def test_only_active_members_of_this_workspace_who_are_still_instance_admins(self):
        for name, active, deleted in (("gone", False, "NULL"), ("former", True, "now()")):
            self.user(name)
            self.join(name, ADMIN, active=active)
            self.instance_admin(name, deleted=deleted)
        self.user("elsewhere")
        self.join("elsewhere", ADMIN, ws=self.workspace("other"))
        self.instance_admin("elsewhere")
        self.assertEqual([m["user_id"] for m in self.protected("admin")], [str(self.users["root"])])


class ResendInvitation(WorkspaceCase):
    def setUp(self):
        super().setUp()
        self.address = f"new.{self.tag}@example.invalid"
        self.invited = self.invite(self.address, MEMBER)

    # ---- fixtures ------------------------------------------------------------------------
    def invite(self, email, role, ws=None, deleted="NULL"):
        row_id = uuid.uuid4()
        self.conn.execute(
            f"""INSERT INTO workspace_member_invites (id, email, accepted, token, role, workspace_id, created_by_id, deleted_at, created_at, updated_at)
                VALUES (%s, %s, false, %s, %s, %s, %s, {deleted}, now(), now())""",
            (row_id, email, uuid.uuid4().hex, role, (ws or self.ws)["id"], self.users["admin"]))
        return row_id

    def live(self, email=None):
        return self.conn.execute(
            "SELECT id, email, role FROM workspace_member_invites WHERE workspace_id = %s AND email = %s AND deleted_at IS NULL",
            (self.ws["id"], email or self.address)).fetchall()

    def plane_stand_in(self, fail=None, forget=False):
        """What Plane does with the two calls, done in the test's own transaction. `fail` is the
        method Plane refuses; `forget` makes it answer the invitation without writing one."""
        calls = []

        def as_user(ctx, method, path, body=None, ok=(200, 201, 204)):
            calls.append((method, path, body))
            if method == fail:
                raise ApiError(403, "Plane refused this for your account: no")
            if method == "DELETE":
                # clock_timestamp(): now() is the same for the whole test transaction, and (email, workspace, deleted_at) is unique
                self.conn.execute("UPDATE workspace_member_invites SET deleted_at = clock_timestamp() WHERE id = %s", (path.rstrip("/").rsplit("/", 1)[1],))
            elif not forget:
                for item in body["emails"]:
                    self.invite(item["email"].strip().lower(), item["role"])
            return {"message": "Emails sent successfully"}
        return calls, as_user

    def resend(self, who, body, **plane_does):
        handler, ctx = self.ctx_for(who, "POST", "/members/invitations/resend", {}, body)
        calls, as_user = self.plane_stand_in(**plane_does)
        with mock.patch.object(members.plane, "as_user", side_effect=as_user):
            try:
                return json.loads(dumps(handler(ctx))), calls
            except ApiError as exc:
                return exc, calls

    def refused(self, who, body, code, message, error_code=None):
        result, calls = self.resend(who, body)
        self.assertIsInstance(result, ApiError, body)
        self.assertEqual((result.code, result.message), (code, message), body)
        if error_code:
            self.assertEqual(result.extra, {"error_code": error_code})
        self.assertEqual(calls, [])                         # Plane never sees a request
        self.assertEqual([r["id"] for r in self.live()], [self.invited])   # and the invitation is as it was

    # ---- sending again ---------------------------------------------------------------------
    def test_withdraws_the_invitation_and_invites_the_same_address_with_the_same_role(self):
        result, calls = self.resend("admin", {"email": self.address})
        base = f"/api/workspaces/{self.ws['slug']}/invitations/"
        self.assertEqual(calls, [("DELETE", f"{base}{self.invited}/", None),
                                 ("POST", base, {"emails": [{"email": self.address, "role": MEMBER}]})])
        (fresh,) = self.live()
        self.assertNotEqual(fresh["id"], self.invited)      # a new invitation, so a new link
        self.assertEqual(result["invitation"], {"id": str(fresh["id"]), "email": self.address, "role": MEMBER})
        self.assertEqual(result["message"], f"A new invitation was sent to {self.address}. The link in the earlier email no longer works.")

    def test_it_can_be_sent_again_and_again(self):
        first, _ = self.resend("root", {"email": self.address})
        second, calls = self.resend("admin", {"email": self.address})
        self.assertEqual(calls[0][1], f"/api/workspaces/{self.ws['slug']}/invitations/{first['invitation']['id']}/")
        self.assertNotEqual(second["invitation"]["id"], first["invitation"]["id"])
        self.assertEqual(len(self.live()), 1)

    def test_the_address_is_found_however_it_is_typed(self):
        result, calls = self.resend("admin", {"email": f"  NEW.{self.tag}@Example.Invalid "})
        self.assertEqual(calls[0], ("DELETE", f"/api/workspaces/{self.ws['slug']}/invitations/{self.invited}/", None))
        self.assertEqual(result["invitation"]["email"], self.address)

    def test_an_address_stored_in_capitals_is_found_as_the_page_shows_it(self):
        shown = f"Mixed.{self.tag}@Example.invalid"         # made through Plane's public API, which keeps the spelling
        mixed = self.invite(shown, GUEST)
        result, calls = self.resend("admin", {"email": shown})
        self.assertEqual(calls, [("DELETE", f"/api/workspaces/{self.ws['slug']}/invitations/{mixed}/", None),
                                 ("POST", f"/api/workspaces/{self.ws['slug']}/invitations/", {"emails": [{"email": shown, "role": GUEST}]})])
        self.assertEqual(result["invitation"]["email"], shown.lower())

    # ---- refused before Plane is asked -----------------------------------------------------
    def test_only_a_workspace_admin(self):
        self.refused("member", {"email": self.address}, 403, "Only a workspace admin can send an invitation again")

    def test_the_address_is_required_and_must_be_text(self):
        self.refused("admin", {}, 400, "email is required")
        self.refused("admin", {"email": "   "}, 400, "email is required")
        self.refused("admin", {"email": ["a@b.c"]}, 400, "email must be text")

    def test_there_must_be_a_pending_invitation_in_this_workspace(self):
        other = f"other.{self.tag}@example.invalid"
        self.invite(other, MEMBER, ws=self.workspace("other"))           # invited to another workspace
        gone = f"gone.{self.tag}@example.invalid"
        self.invite(gone, MEMBER, deleted="now()")                       # withdrawn
        for email in (other, gone, f"nobody.{self.tag}@example.invalid"):
            self.refused("admin", {"email": email}, 404, f"There is no pending invitation for {email} in this workspace", "INVITATION_NOT_FOUND")

    def test_somebody_who_is_a_member_by_now_is_not_invited_again(self):
        self.conn.execute("UPDATE users SET email = %s WHERE id = %s", (self.address, self.users["member"]))
        self.refused("admin", {"email": self.address}, 400,
                     f"{self.address} is already a member of this workspace; remove the invitation instead", "ALREADY_A_MEMBER")

    # ---- when Plane does not do its part ---------------------------------------------------
    def test_if_plane_does_not_withdraw_nothing_else_is_asked(self):
        result, calls = self.resend("admin", {"email": self.address}, fail="DELETE")
        self.assertEqual((result.code, result.message), (403, "Plane refused this for your account: no"))
        self.assertEqual([c[0] for c in calls], ["DELETE"])
        self.assertEqual([r["id"] for r in self.live()], [self.invited])

    def test_if_plane_withdraws_but_does_not_invite_the_answer_says_so(self):
        result, calls = self.resend("admin", {"email": self.address}, fail="POST")
        self.assertEqual(result.code, 403)
        self.assertEqual(result.message, f"The earlier invitation to {self.address} was withdrawn, but the new one was not sent "
                                         f"(Plane refused this for your account: no). Invite {self.address} again with Add member.")
        self.assertEqual(result.extra, {"error_code": "INVITATION_WITHDRAWN_NOT_SENT"})

    def test_plane_saying_yes_without_making_an_invitation_is_not_believed(self):
        result, calls = self.resend("admin", {"email": self.address}, forget=True)
        self.assertEqual((result.code, result.extra), (502, {"error_code": "INVITATION_WITHDRAWN_NOT_SENT"}))
        self.assertEqual(result.message, f"The earlier invitation to {self.address} was withdrawn, but Plane did not make a new one. "
                                         f"Invite {self.address} again with Add member.")


if __name__ == "__main__":
    unittest.main()
