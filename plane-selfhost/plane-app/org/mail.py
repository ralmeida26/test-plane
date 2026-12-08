"""Email from org-api, with the instance's own SMTP settings.

Plane keeps them in God mode → Email (the instance_configurations table), fills them from EMAIL_*
in plane.env on a fresh install (configure_instance) and falls back to the environment when a row is
empty; the same here. The password is stored encrypted by Plane: it is read with Plane's own recipe
(plane/license/utils/encryption.py: Fernet, key = PBKDF2-SHA256 of SECRET_KEY, salt "salt",
100000 rounds), which is why the org-api service gets SECRET_KEY in docker-compose.yaml.

  settings(conn, keys=KEYS)               the seven EMAIL_* values, password decrypted; or the
                                          rows `keys` (signup.py reads the authentication switches)
  send(conn, to, subject, text, html)     one message, or NotConfigured (no host / no sender /
                                          a password this SECRET_KEY cannot read)
"""

import base64
import hashlib
import logging
import os
import smtplib
from email.message import EmailMessage
from email.utils import formatdate, make_msgid

log = logging.getLogger("org")
SECRET_KEY = os.environ.get("SECRET_KEY", "")
KEYS = ("EMAIL_HOST", "EMAIL_PORT", "EMAIL_HOST_USER", "EMAIL_HOST_PASSWORD", "EMAIL_USE_TLS", "EMAIL_USE_SSL", "EMAIL_FROM")
TRUE = ("1", "true", "True", "TRUE", "yes", "on")


class NotConfigured(Exception):
    """The instance cannot send email. `reason`: no_smtp (no host or no sender) or secret_key."""

    def __init__(self, reason, message):
        super().__init__(message)
        self.reason = reason


def fernet_key():
    return base64.urlsafe_b64encode(hashlib.pbkdf2_hmac("sha256", SECRET_KEY.encode(), b"salt", 100000))


def decrypt(value):
    """A value Plane stored with is_encrypted (Plane's decrypt_data)."""
    if not value:
        return ""
    from cryptography.fernet import Fernet, InvalidToken
    try:
        return Fernet(fernet_key()).decrypt(value.encode()).decode()
    except (InvalidToken, ValueError) as exc:
        raise NotConfigured("secret_key", "org-api cannot read the mail password: its SECRET_KEY is not Plane's") from exc


def encrypt(value):
    """As Plane's encrypt_data stores it (the tests write a password this way)."""
    from cryptography.fernet import Fernet
    return Fernet(fernet_key()).encrypt(value.encode()).decode()


def settings(conn, keys=KEYS):
    rows = conn.execute("SELECT key, value, is_encrypted FROM instance_configurations WHERE key = ANY(%s)", (list(keys),)).fetchall()
    found = {}
    for row in rows:
        value = row["value"] or ""
        found[row["key"]] = decrypt(value) if row["is_encrypted"] and value else value
    for key in keys:
        if not found.get(key):
            found[key] = os.environ.get(key, "")
    return found


def send(conn, to, subject, text, html=None):
    s = settings(conn)
    if not s["EMAIL_HOST"]:
        raise NotConfigured("no_smtp", "the instance has no email settings (EMAIL_HOST is empty)")
    sender = s["EMAIL_FROM"] or s["EMAIL_HOST_USER"]
    if not sender:
        raise NotConfigured("no_smtp", "the instance has no sender address (EMAIL_FROM is empty)")
    msg = EmailMessage()
    msg["Subject"], msg["From"], msg["To"] = subject, sender, to
    msg["Date"], msg["Message-ID"] = formatdate(localtime=True), make_msgid()
    msg.set_content(text)
    if html:
        msg.add_alternative(html, subtype="html")
    port = int(s["EMAIL_PORT"] or 587)
    use_ssl, use_tls = s["EMAIL_USE_SSL"] in TRUE, s["EMAIL_USE_TLS"] in TRUE
    with (smtplib.SMTP_SSL if use_ssl else smtplib.SMTP)(s["EMAIL_HOST"], port, timeout=30) as smtp:
        if use_tls and not use_ssl:
            smtp.starttls()
        if s["EMAIL_HOST_USER"]:
            smtp.login(s["EMAIL_HOST_USER"], s["EMAIL_HOST_PASSWORD"])
        smtp.send_message(msg)
    log.info("mail sent to %s: %s", to, subject)
