"""Tests for setup.py and mail.py: invite first for the first account too. They run against the
real database inside a transaction that is rolled back; for the test only, the instance is marked
not set up and its admins taken out. Plane and the mail server are never called: plane.forward_raw
and mail.send (or smtplib) are replaced, and what would have gone to them is looked at instead. The
browser that opened the link is stood for by the cookie the link sets (setup.COOKIE), handed back as
the form's Cookie header."""

import os
import smtplib
import unittest
import uuid
from datetime import timedelta
from email.message import Message
from unittest import mock
from urllib.parse import parse_qs, urlencode, urlsplit

import psycopg

import core
import mail
import setup
from core import ApiError, Ctx, Raw

try:
    with core.connect() as _c:
        _c.execute("SELECT 1 FROM custom_setup_invitation LIMIT 1")
    DB_READY = True
except psycopg.Error:
    DB_READY = False

FORM_TYPE = "application/x-www-form-urlencoded"
HEADERS = {"Content-Type": FORM_TYPE, "Cookie": "csrftoken=c5rf", "X-CSRFToken": "c5rf", "Origin": "http://plane.test",
           "X-Forwarded-Proto": "http", "User-Agent": "tests"}
INTO_GOD_MODE = "http://plane.test/god-mode/general/"


def plane_answers(location=INTO_GOD_MODE):
    """What Plane answers to the form: a redirect, with God mode's session cookie."""
    headers = Message()
    headers["Location"] = location
    headers["Set-Cookie"] = "admin-session-id=s3ss10n; Path=/; HttpOnly"
    headers["Set-Cookie"] = "csrftoken=c5rf; Path=/"
    headers["Content-Type"] = "text/html; charset=utf-8"
    headers["Server"] = "gunicorn"
    return 302, headers, b""


@unittest.skipUnless(DB_READY, "no database with the custom tables reachable")
class SetupInvitation(unittest.TestCase):
    def setUp(self):
        self.conn = core.connect()
        self.conn.execute("UPDATE instances SET is_setup_done = false")
        self.conn.execute("DELETE FROM instance_admins")
        self.tag = uuid.uuid4().hex[:10]
        self.email = f"first.{self.tag}@example.invalid"

    def tearDown(self):
        self.conn.rollback()
        self.conn.close()

    # ---- calling the endpoints the way server.py does ----------------------------------------
    def handler(self, method, path):
        for m, regex, fn, flags in core.ROUTES:
            if m == method and regex.match("/org/api" + path):
                return fn, flags
        self.fail(f"no route for {method} {path}")

    def post_form(self, email=None, forward=None, send=None, headers=None, token=None, **fields):
        """The form as God mode posts it; `token` is the cookie of the link this browser opened."""
        form = {"email": self.email if email is None else email, "password": "Str0ng-pass-word!", "first_name": "Rita",
                "last_name": "Novak", "company_name": "Axxion", "is_telemetry_enabled": "True", "csrfmiddlewaretoken": "c5rf", **fields}
        raw = urlencode({k: v for k, v in form.items() if v is not None}).encode()
        fn, flags = self.handler("POST", "/setup/sign-up")
        self.assertTrue(flags["raw"])
        self.assertFalse(flags["auth"])
        sent_headers = headers if headers is not None else dict(HEADERS)
        if token:
            sent_headers = {**sent_headers, "Cookie": f"{sent_headers.get('Cookie', '')}; {setup.COOKIE}={token}".strip("; ")}
        ctx = Ctx(self.conn, None, None, None, {}, {}, {}, cookie=sent_headers.get("Cookie"), host="plane.test", headers=sent_headers, raw=raw)
        with mock.patch.object(setup.plane, "forward_raw", side_effect=forward or (lambda *a, **k: plane_answers())) as forwarded, \
                mock.patch.object(setup.mail, "send", side_effect=send) as sent:
            try:
                answer = fn(ctx)
            except ApiError as exc:
                answer = exc
        return answer, forwarded, sent

    def open_link(self, token, headers=None):
        fn, flags = self.handler("GET", "/setup/join")
        self.assertFalse(flags["auth"])
        return fn(Ctx(self.conn, None, None, None, {"token": token}, {}, {}, host="plane.test", headers=headers or {}))

    def cookie_of(self, answer):
        """(token, header) of the cookie the link's answer sets in the browser, or (None, None)."""
        for name, value in answer.headers:
            if name == "Set-Cookie" and value.startswith(setup.COOKIE + "="):
                return value.split(";")[0].split("=", 1)[1], value
        return None, None

    def state(self, token=None):
        fn, flags = self.handler("GET", "/setup/state")
        self.assertFalse(flags["auth"])
        cookie = f"csrftoken=c5rf; {setup.COOKIE}={token}" if token else "csrftoken=c5rf"
        return fn(Ctx(self.conn, None, None, None, {}, {}, {}, cookie=cookie, host="plane.test", headers={"Cookie": cookie}))

    def invite(self, body, send=None):
        fn, flags = self.handler("POST", "/setup/invite")
        self.assertFalse(flags["auth"])
        ctx = Ctx(self.conn, None, None, None, {}, body, {}, host="plane.test", headers=dict(HEADERS))
        with mock.patch.object(setup.mail, "send", side_effect=send) as sent:
            try:
                return fn(ctx), sent
            except ApiError as exc:
                return exc, sent

    def back_to_the_form(self, answer):
        """The state and the fields of a redirect back to God mode's form."""
        self.assertIsInstance(answer, Raw, answer)
        self.assertEqual(answer.status, 302)
        location = dict(answer.headers)["Location"]
        self.assertTrue(location.startswith(setup.FORM + "?"), location)
        return {k: v[0] for k, v in parse_qs(urlsplit(location).query).items()}

    def rows(self, email=None):
        return self.conn.execute(
            "SELECT * FROM custom_setup_invitation WHERE email = %s ORDER BY created_at", (email or self.email,)).fetchall()

    def mailed(self, sent):
        """(to, subject, text) of the one message handed to mail.send."""
        sent.assert_called_once()
        conn, to, subject, text, html = sent.call_args.args
        self.assertIs(conn, self.conn)
        self.assertIn(text.split("?token=")[1].split()[0], html)
        return to, subject, text

    # ---- the form -------------------------------------------------------------------------------
    def test_the_first_submit_sends_an_invitation_and_saves_nothing_in_plane(self):
        answer, forwarded, sent = self.post_form()
        q = self.back_to_the_form(answer)
        self.assertEqual((q["setup_invitation"], q["email"], q["first_name"], q["last_name"], q["company"]),
                         ("sent", self.email, "Rita", "Novak", "Axxion"))
        self.assertIn("valid_until", q)
        self.assertNotIn("password", q)
        forwarded.assert_not_called()                       # Plane has not seen the form
        to, subject, text = self.mailed(sent)
        self.assertEqual((to, subject), (self.email, "Your invitation to set up Plane at plane.test"))
        self.assertIn("Hello Rita,", text)
        self.assertIn("http://plane.test/org/api/setup/join?token=", text)
        self.assertIn("valid for 7 days", text)
        self.assertNotIn("Str0ng", text)
        (row,) = self.rows()
        self.assertIn(row["token"], text)
        self.assertEqual((row["first_name"], row["last_name"], row["company"]), ("Rita", "Novak", "Axxion"))
        self.assertIsNone(row["accepted_at"])
        self.assertIsNone(row["used_at"])

    def test_until_the_link_is_opened_the_form_waits_and_sends_nothing_again(self):
        self.post_form()
        answer, forwarded, sent = self.post_form()
        q = self.back_to_the_form(answer)
        self.assertEqual(q["setup_invitation"], "waiting")
        self.assertTrue(q["sent_at"] and q["valid_until"])
        sent.assert_not_called()
        forwarded.assert_not_called()
        self.assertEqual(len(self.rows()), 1)

    def test_the_link_lets_the_form_through_to_plane_in_the_browser_that_opened_it(self):
        self.post_form()
        (row,) = self.rows()
        link = self.open_link(row["token"])
        q = self.back_to_the_form(link)
        self.assertEqual((q["setup_invitation"], q["email"], q["first_name"], q["last_name"], q["company"]),
                         ("accepted", self.email, "Rita", "Novak", "Axxion"))
        self.assertIsNotNone(self.rows()[0]["accepted_at"])
        token, header = self.cookie_of(link)                                      # this browser now holds the token
        self.assertEqual(token, row["token"])
        self.assertIn("; Path=/; Max-Age=", header)
        self.assertTrue(header.endswith("; HttpOnly; SameSite=Lax"), header)      # http://plane.test: not Secure
        max_age = int(header.split("Max-Age=")[1].split(";")[0])
        self.assertTrue(6 * 86400 < max_age <= 7 * 86400, max_age)                # until the link expires
        self.assertEqual(self.cookie_of(self.open_link(row["token"]))[0], token)  # again: still fine
        answer, forwarded, sent = self.post_form(token=token, first_name="Rita", last_name="Novak")
        sent.assert_not_called()
        forwarded.assert_called_once()
        host, method, path, data, headers = forwarded.call_args.args
        self.assertEqual((host, method, path), ("plane.test", "POST", "/api/instances/admins/sign-up/"))
        self.assertEqual(parse_qs(data.decode())["email"], [self.email])          # the form, as posted
        self.assertEqual(parse_qs(data.decode())["csrfmiddlewaretoken"], ["c5rf"])
        self.assertEqual({k: headers[k] for k in ("Cookie", "X-CSRFToken", "Origin", "Content-Type")},
                         {"Cookie": "csrftoken=c5rf", "X-CSRFToken": "c5rf", "Origin": "http://plane.test", "Content-Type": FORM_TYPE})   # ours stays here
        self.assertIsInstance(answer, Raw)                                        # Plane's answer, as it is
        self.assertEqual(answer.status, 302)
        self.assertEqual([v for k, v in answer.headers if k == "Location"], [INTO_GOD_MODE])
        self.assertEqual([v for k, v in answer.headers if k == "Set-Cookie"],
                         ["admin-session-id=s3ss10n; Path=/; HttpOnly", "csrftoken=c5rf; Path=/",
                          f"{setup.COOKIE}=; Path=/; Max-Age=0; HttpOnly; SameSite=Lax"])              # and ours is cleared
        self.assertNotIn("Server", dict(answer.headers))
        self.assertIsNotNone(self.rows()[0]["used_at"])

    def test_without_the_cookie_the_form_waits_whoever_types_the_address(self):
        """Knowing the address is not enough: the link must have been opened in this browser."""
        self.post_form()
        token = self.cookie_of(self.open_link(self.rows()[0]["token"]))[0]
        for wrong in (None, "not-the-token", token[:-1]):
            answer, forwarded, sent = self.post_form(token=wrong, password="Mallory-s-0wn!")
            self.assertEqual(self.back_to_the_form(answer)["setup_invitation"], "waiting")
            forwarded.assert_not_called()
            sent.assert_not_called()
        self.assertIsNone(self.rows()[0]["used_at"])
        # The cookie is for its own address: another address typed in that browser gets its own invitation.
        other = f"other.{self.tag}@example.invalid"
        answer, forwarded, sent = self.post_form(email=other, token=token)
        self.assertEqual(self.back_to_the_form(answer)["setup_invitation"], "sent")
        forwarded.assert_not_called()
        self.assertEqual(self.mailed(sent)[0], other)
        answer, forwarded, _ = self.post_form(token=token)                       # the right browser still gets through
        forwarded.assert_called_once()

    def test_the_state_tells_god_js_whether_this_browser_opened_a_link(self):
        nothing = {"setup_done": False, "link_opened": False, "email": None, "valid_until": None}
        self.assertEqual(self.state(), nothing)
        self.post_form()
        (row,) = self.rows()
        self.assertEqual(self.state(row["token"]), nothing)                      # sent, not opened: the token alone is not it
        token = self.cookie_of(self.open_link(row["token"]))[0]
        opened = self.state(token)
        self.assertEqual((opened["setup_done"], opened["link_opened"], opened["email"]), (False, True, self.email))
        self.assertEqual(opened["valid_until"], row["created_at"] + timedelta(days=7))
        self.assertEqual(self.state("not-the-token"), nothing)
        self.conn.execute("UPDATE custom_setup_invitation SET created_at = now() - interval '8 days' WHERE id = %s", (row["id"],))
        self.assertEqual(self.state(token), nothing)                             # expired

    def test_behind_https_the_cookie_is_secure(self):
        self.post_form()
        _, header = self.cookie_of(self.open_link(self.rows()[0]["token"], headers={"X-Forwarded-Proto": "https"}))
        self.assertTrue(header.endswith("; HttpOnly; SameSite=Lax; Secure"), header)

    def test_plane_s_own_refusal_leaves_the_invitation_open(self):
        self.post_form()
        token = self.cookie_of(self.open_link(self.rows()[0]["token"]))[0]
        refused = lambda *a, **k: plane_answers("http://plane.test/god-mode/?error_code=5021&error_message=PASSWORD_TOO_WEAK&email=" + self.email)
        answer, forwarded, _ = self.post_form(token=token, forward=refused)
        forwarded.assert_called_once()
        self.assertIn("error_code=5021", dict(answer.headers)["Location"])
        self.assertNotIn(setup.COOKIE, " ".join(v for k, v in answer.headers if k == "Set-Cookie"))   # the cookie stays
        self.assertIsNone(self.rows()[0]["used_at"])

    def test_once_the_instance_is_set_up_the_form_and_the_link_are_plane_s(self):
        self.post_form()
        token = self.rows()[0]["token"]
        self.conn.execute("UPDATE instances SET is_setup_done = true")
        answer, forwarded, sent = self.post_form(email=f"second.{self.tag}@example.invalid")
        forwarded.assert_called_once()                      # Plane answers ADMIN_ALREADY_EXIST itself
        sent.assert_not_called()
        self.assertIsInstance(answer, Raw)
        link = self.open_link(token)
        self.assertEqual((link.status, dict(link.headers)["Location"]), (302, "/god-mode/"))
        self.assertEqual(self.cookie_of(link), (None, None))
        self.assertIsNone(self.rows()[0]["accepted_at"])
        self.assertEqual(self.invite({"email": self.email})[0].code, 409)
        self.assertEqual(self.state(token), {"setup_done": True, "link_opened": False, "email": None, "valid_until": None})

    def test_after_seven_days_the_link_is_dead_and_a_new_invitation_goes_out(self):
        self.post_form()
        (old,) = self.rows()
        self.conn.execute("UPDATE custom_setup_invitation SET created_at = now() - interval '8 days', accepted_at = now() - interval '7 days 1 hour' WHERE id = %s", (old["id"],))
        link = self.open_link(old["token"])
        q = self.back_to_the_form(link)
        self.assertEqual((q["setup_invitation"], q["email"], q["first_name"]), ("expired", self.email, "Rita"))
        self.assertIn("expired_at", q)
        self.assertEqual(self.cookie_of(link), (None, None))
        answer, forwarded, sent = self.post_form()
        self.assertEqual(self.back_to_the_form(answer)["setup_invitation"], "sent")
        forwarded.assert_not_called()
        sent.assert_called_once()
        self.assertEqual(len(self.rows()), 2)

    def test_an_unknown_link(self):
        for token in ("", "nope", str(uuid.uuid4())):
            q = self.back_to_the_form(self.open_link(token))
            self.assertEqual(q, {"setup_invitation": "unknown"})

    def test_when_the_email_cannot_be_sent_the_form_says_why_and_keeps_nothing(self):
        for failing, reason in ((mail.NotConfigured("no_smtp", "no host"), "no_smtp"),
                                (mail.NotConfigured("secret_key", "other key"), "secret_key"),
                                (smtplib.SMTPAuthenticationError(535, b"bad credentials"), "smtp_error"),
                                (OSError("connection refused"), "smtp_error")):
            answer, forwarded, sent = self.post_form(send=failing)
            q = self.back_to_the_form(answer)
            self.assertEqual((q["setup_invitation"], q["reason"], q["email"]), ("failed", reason, self.email))
            forwarded.assert_not_called()
            self.assertEqual(self.rows(), [])

    def test_a_form_without_an_email_is_plane_s_and_another_body_is_refused(self):
        answer, forwarded, sent = self.post_form(email="")
        forwarded.assert_called_once()                      # Plane says what is missing
        sent.assert_not_called()
        self.assertIsInstance(answer, Raw)
        answer, forwarded, sent = self.post_form(headers={**HEADERS, "Content-Type": "application/json"})
        self.assertIsInstance(answer, ApiError)
        self.assertEqual(answer.code, 415)
        forwarded.assert_not_called()
        sent.assert_not_called()

    def test_the_address_is_matched_without_case_and_kept_in_lower_case(self):
        shouted = f"First.{self.tag}@Example.INVALID"
        answer, _, sent = self.post_form(email=shouted)
        self.assertEqual(self.back_to_the_form(answer)["email"], self.email)
        self.assertEqual(self.mailed(sent)[0], self.email)
        token = self.cookie_of(self.open_link(self.rows()[0]["token"]))[0]
        answer, forwarded, _ = self.post_form(email=shouted, token=token)
        forwarded.assert_called_once()

    # ---- send it again --------------------------------------------------------------------------
    def test_send_it_again(self):
        result, sent = self.invite({"email": f"First.{self.tag}@Example.Invalid", "first_name": "Rita", "company": "Axxion"})
        self.assertEqual((result["sent"], result["email"]), (True, self.email))
        self.assertIn("valid_until", result)
        self.mailed(sent)
        self.assertEqual((self.rows()[0]["first_name"], self.rows()[0]["company"]), ("Rita", "Axxion"))
        again, sent = self.invite({"email": self.email})
        self.assertEqual(again.code, 429)                   # a moment ago
        sent.assert_not_called()
        self.conn.execute("UPDATE custom_setup_invitation SET created_at = now() - interval '2 minutes' WHERE email = %s", (self.email,))
        result, sent = self.invite({"email": self.email})
        self.assertTrue(result["sent"])
        self.assertEqual(len(self.rows()), 2)
        first, second = self.rows()
        self.assertNotEqual(first["token"], second["token"])
        # The earlier link keeps working (both went to the same address) and lets the form through in its browser.
        link = self.open_link(first["token"])
        self.assertEqual(self.back_to_the_form(link)["setup_invitation"], "accepted")
        answer, forwarded, _ = self.post_form(token=self.cookie_of(link)[0])
        forwarded.assert_called_once()
        self.assertEqual(answer.status, 302)
        self.assertIsNotNone(self.rows()[0]["used_at"])
        self.assertIsNone(self.rows()[1]["used_at"])
        self.assertEqual(self.invite({"email": "not an address"})[0].code, 400)
        self.assertEqual(self.invite({})[0].code, 400)
        failed, _ = self.invite({"email": f"other.{self.tag}@example.invalid"}, send=mail.NotConfigured("no_smtp", "no host"))
        self.assertEqual((failed.code, failed.extra["reason"]), (503, "no_smtp"))
        failed, _ = self.invite({"email": f"other.{self.tag}@example.invalid"}, send=smtplib.SMTPException("refused"))
        self.assertEqual((failed.code, failed.extra["reason"]), (502, "smtp_error"))


@unittest.skipUnless(DB_READY, "no database with the custom tables reachable")
class MailSettings(unittest.TestCase):
    def setUp(self):
        self.conn = core.connect()

    def tearDown(self):
        self.conn.rollback()
        self.conn.close()

    def set(self, key, value):
        done = self.conn.execute("UPDATE instance_configurations SET value = %s WHERE key = %s", (value, key)).rowcount
        if done != 1:
            self.skipTest(f"the instance has no {key} row (configure_instance has not run)")

    def test_the_settings_come_from_the_instance_and_the_password_is_decrypted_with_plane_s_recipe(self):
        with mock.patch.object(mail, "SECRET_KEY", "a-test-key"):
            self.set("EMAIL_HOST", "smtp.test")
            self.set("EMAIL_HOST_PASSWORD", mail.encrypt("pa55"))
            s = mail.settings(self.conn)
            self.assertEqual((s["EMAIL_HOST"], s["EMAIL_HOST_PASSWORD"]), ("smtp.test", "pa55"))
        with mock.patch.object(mail, "SECRET_KEY", "another-key"):
            with self.assertRaises(mail.NotConfigured) as caught:
                mail.settings(self.conn)
            self.assertEqual(caught.exception.reason, "secret_key")

    def test_an_empty_row_falls_back_to_the_environment_like_plane(self):
        self.set("EMAIL_FROM", "")
        with mock.patch.dict(os.environ, {"EMAIL_FROM": "Plane <plane@example.invalid>"}):
            self.assertEqual(mail.settings(self.conn)["EMAIL_FROM"], "Plane <plane@example.invalid>")
        with mock.patch.dict(os.environ, {"EMAIL_FROM": ""}):
            self.assertEqual(mail.settings(self.conn)["EMAIL_FROM"], "")

    def test_send_talks_smtp_the_way_plane_does(self):
        base = {"EMAIL_HOST": "smtp.test", "EMAIL_PORT": "587", "EMAIL_HOST_USER": "u", "EMAIL_HOST_PASSWORD": "p",
                "EMAIL_USE_TLS": "1", "EMAIL_USE_SSL": "0", "EMAIL_FROM": "Plane <plane@example.invalid>"}
        with mock.patch.object(mail, "settings", return_value=base), mock.patch.object(mail.smtplib, "SMTP") as SMTP:
            mail.send(self.conn, "to@example.invalid", "Subj", "text", "<p>html</p>")
            SMTP.assert_called_once_with("smtp.test", 587, timeout=30)
            smtp = SMTP.return_value.__enter__.return_value
            smtp.starttls.assert_called_once()
            smtp.login.assert_called_once_with("u", "p")
            (msg,) = smtp.send_message.call_args.args
            self.assertEqual((msg["To"], msg["From"], msg["Subject"]), ("to@example.invalid", "Plane <plane@example.invalid>", "Subj"))
            self.assertEqual(msg.get_body(("plain",)).get_content().strip(), "text")
            self.assertIn("<p>html</p>", msg.get_body(("html",)).get_content())
        with mock.patch.object(mail, "settings", return_value={**base, "EMAIL_USE_SSL": "1", "EMAIL_USE_TLS": "0", "EMAIL_PORT": "465"}), \
                mock.patch.object(mail.smtplib, "SMTP_SSL") as SMTP_SSL:
            mail.send(self.conn, "to@example.invalid", "Subj", "text")
            SMTP_SSL.assert_called_once_with("smtp.test", 465, timeout=30)
            SMTP_SSL.return_value.__enter__.return_value.starttls.assert_not_called()
        with mock.patch.object(mail, "settings", return_value={**base, "EMAIL_HOST": ""}):
            with self.assertRaises(mail.NotConfigured) as caught:
                mail.send(self.conn, "to@example.invalid", "Subj", "text")
            self.assertEqual(caught.exception.reason, "no_smtp")
        with mock.patch.object(mail, "settings", return_value={**base, "EMAIL_FROM": "", "EMAIL_HOST_USER": ""}):
            with self.assertRaises(mail.NotConfigured):
                mail.send(self.conn, "to@example.invalid", "Subj", "text")
