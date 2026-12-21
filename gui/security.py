"""Who may use the GUI.

The GUI can start programs and delete files, so every request passes
access_decision() first:

- Requests from this computer to a localhost name are trusted, no login.
  Insisting on a localhost Host header stops DNS rebinding, where a web page
  re-points its own domain at 127.0.0.1 to reach the GUI.
- A state-changing request whose Origin isn't this server is refused. Browsers
  send Origin on cross-site POST/DELETE, so this stops any open web page from
  silently driving the GUI (CSRF), even "simple" text/plain posts that skip
  CORS preflight.
- Any other device (only possible when started with --lan) is refused until a
  password is set, then must log in.
"""
import ipaddress
import time
from urllib.parse import urlsplit

from werkzeug.security import check_password_hash, generate_password_hash

LOOPBACK_NAMES = {"localhost", "127.0.0.1", "::1"}
SAFE_METHODS = {"GET", "HEAD", "OPTIONS"}
PUBLIC_PATHS = ("/login", "/static/")
MIN_PASSWORD_LENGTH = 8
FAILED_LOGIN_DELAY = 1.0


def _host_name(host):
    return (urlsplit("//" + (host or "")).hostname or "").lower()


def _is_loopback(addr):
    try:
        return ipaddress.ip_address(addr or "").is_loopback
    except ValueError:
        return False


def access_decision(method, path, host, origin, remote_addr, password_set, logged_in):
    """None if the request may proceed, else (http_status, reason)."""
    if method not in SAFE_METHODS and origin is not None:
        if origin == "null" or urlsplit(origin).netloc.lower() != (host or "").lower():
            return 403, "Refused a request sent from another website."

    if _is_loopback(remote_addr):
        if _host_name(host) in LOOPBACK_NAMES:
            return None
        if not password_set:
            return 403, "Open the GUI at http://localhost:5050 on this computer."
    elif not password_set:
        return 403, ("Access from other devices needs a password. Set one in the "
                     "Process Control tab on the computer running the GUI.")

    if logged_in or path.startswith(PUBLIC_PATHS):
        return None
    return 401, "Log in first."


def hash_password(password):
    return generate_password_hash(password)


def password_matches(state, password):
    stored = state.get("password_hash")
    return bool(stored) and check_password_hash(stored, password or "")


def session_token(state):
    """Stored in the login cookie; changes whenever the password does, which
    logs every device out."""
    return (state.get("password_hash") or "")[-24:]
