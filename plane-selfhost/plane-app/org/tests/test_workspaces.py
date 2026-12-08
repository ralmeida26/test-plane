"""Tests for workspaces.py: an installation holds MAX_WORKSPACES workspaces. Run against the real
database inside a transaction that is rolled back (the fixture is test_members.WorkspaceCase, which
adds one throw-away workspace to whatever the database holds). Plane itself is not called:
plane.forward is replaced, and what would have been handed on to Plane is looked at instead."""

import json
from unittest import mock

import core
import workspaces
from core import ApiError, Ctx, dumps
from test_members import WorkspaceCase

CREATED = (201, {"id": "new", "slug": "second"})
BODY = {"name": "Second", "slug": "second", "organization_size": "2-10"}
COOKIE = {"Cookie": "session-id=abc123"}


class WorkspaceLimit(WorkspaceCase):
    def setUp(self):
        super().setUp()
        self.here = workspaces.existing(self.conn)          # the database's own workspaces and the fixture's one

    def call(self, method, path, limit, query=None, body=None, cookie="session-id=abc123; csrftoken=x", plane_says=CREATED):
        """An endpoint that asks for no sign-in and no workspace, called the way server.py does, with the limit set."""
        for m, regex, handler, flags in core.ROUTES:
            if m == method and regex.match("/org/api" + path):
                break
        else:
            self.fail(f"no route for {method} {path}")
        self.assertIs(flags["auth"], False)                 # somebody creating their first workspace is in none yet
        ctx = Ctx(self.conn, None, None, None, query or {}, body or {}, {}, cookie=cookie, host="plane.test")
        with mock.patch.object(workspaces, "LIMIT", limit), mock.patch.object(workspaces.plane, "forward", return_value=plane_says) as forward:
            try:
                return handler(ctx), forward
            except ApiError as exc:
                return exc, forward

    def create(self, limit, **kw):
        return self.call("POST", "/workspaces/create", limit, body=BODY, **kw)

    def assert_refused(self, result, forward):
        self.assertIsInstance(result, ApiError)
        self.assertEqual((result.code, result.extra.get("error_code")), (403, "WORKSPACE_LIMIT_REACHED"))
        forward.assert_not_called()                         # Plane never sees the request

    def test_below_the_limit_the_request_is_plane_s(self):
        result, forward = self.create(self.here + 1)
        self.assertEqual(result, CREATED)                   # Plane's status and body, unchanged
        forward.assert_called_once_with("plane.test", "POST", "/api/workspaces/", BODY, COOKIE)

    def test_the_instance_admin_s_request_goes_to_god_mode_s_endpoint(self):
        result, forward = self.create(self.here + 1, query={"via": "instance"})
        self.assertEqual(result, CREATED)
        forward.assert_called_once_with("plane.test", "POST", "/api/instances/workspaces/", BODY, COOKIE)

    def test_at_the_limit_nobody_creates_another_one(self):
        for query in ({}, {"via": "instance"}):             # the instance admin in God mode included
            self.assert_refused(*self.create(self.here, query=query))
        self.assert_refused(*self.create(1))                # workspaces over the limit stay, and still count

    def test_the_refusal_says_why_and_what_to_do(self):
        result, _ = self.create(self.here)
        self.assertEqual(result.extra["limit"], self.here)
        self.assertIn(f"limited to {self.here} workspaces" if self.here > 1 else "limited to one workspace", result.message)
        self.assertIn("ask one of its admins for an invitation", result.message)
        over, _ = self.create(1)
        self.assertIn("limited to one workspace", over.message)
        self.assertIn("it already exists" if self.here == 1 else f"it already has {self.here}", over.message)

    def test_a_deleted_workspace_makes_room_again(self):
        self.assert_refused(*self.create(self.here))
        self.conn.execute("UPDATE workspaces SET deleted_at = now() WHERE id = %s", (self.ws["id"],))
        result, forward = self.create(self.here)
        self.assertEqual(result, CREATED)
        self.assertEqual(forward.call_count, 1)

    def test_zero_means_no_limit(self):
        result, forward = self.create(0)
        self.assertEqual(result, CREATED)
        self.assertEqual(forward.call_count, 1)

    def test_without_a_session_cookie_nothing_is_handed_on(self):
        result, forward = self.create(self.here + 1, cookie=None)
        self.assertEqual(result.code, 401)
        forward.assert_not_called()
        self.assert_refused(*self.create(self.here, cookie=None))      # at the limit the reason comes first

    def test_plane_s_instance_information_says_creation_is_disabled_at_the_limit(self):
        plane_says = (200, {"instance": {"id": "i"}, "config": {"is_workspace_creation_disabled": False, "enable_signup": True}})
        result, forward = self.call("GET", "/workspaces/instance", self.here, plane_says=plane_says, cookie=None)
        forward.assert_called_once_with("plane.test", "GET", "/api/instances/", None, {})
        self.assertEqual(result, (200, {"instance": {"id": "i"}, "config": {"is_workspace_creation_disabled": True, "enable_signup": True}}))

    def test_below_the_limit_and_for_any_other_answer_it_is_passed_on_untouched(self):
        plane_says = (200, {"instance": {"id": "i"}, "config": {"is_workspace_creation_disabled": False}})
        self.assertEqual(self.call("GET", "/workspaces/instance", self.here + 1, plane_says=plane_says)[0], plane_says)
        self.assertEqual(self.call("GET", "/workspaces/instance", 0, plane_says=plane_says)[0], plane_says)
        switched_off = (200, {"instance": {"id": "i"}, "config": {"is_workspace_creation_disabled": True}})
        self.assertEqual(self.call("GET", "/workspaces/instance", self.here + 1, plane_says=switched_off)[0], switched_off)   # Plane's own switch
        for other in ((200, {"is_activated": False, "is_setup_done": False}), (500, None), (200, [])):
            self.assertEqual(self.call("GET", "/workspaces/instance", self.here, plane_says=other)[0], other)

    def test_the_page_is_told_the_limit_and_the_reason(self):
        result, _ = self.call("GET", "/workspaces/limit", self.here)
        answer = json.loads(dumps(result))
        self.assertEqual((answer["limit"], answer["reached"]), (self.here, True))
        self.assertIn("Another workspace cannot be created", answer["message"])
        result, _ = self.call("GET", "/workspaces/limit", self.here + 1)
        self.assertEqual(json.loads(dumps(result)), {"limit": self.here + 1, "reached": False, "message": None})
