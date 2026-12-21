import os
import tempfile
import unittest
from unittest import mock

# Never let a test read or write the real state.json - set before app is imported.
os.environ["FREQUENCY_RECORDER_STATE"] = os.path.join(tempfile.mkdtemp(prefix="fr-test-"), "state.json")

import app as app_module
import security

REMOTE = {"REMOTE_ADDR": "192.168.1.50"}


class AccessDecision(unittest.TestCase):
    def decide(self, **kw):
        args = dict(method="GET", path="/api/settings", host="localhost:5050", origin=None,
                    remote_addr="127.0.0.1", password_set=False, logged_in=False)
        args.update(kw)
        return security.access_decision(**args)

    def test_local_browser_needs_no_login(self):
        self.assertIsNone(self.decide())
        self.assertIsNone(self.decide(host="127.0.0.1:5050", method="POST", origin="http://127.0.0.1:5050"))
        self.assertIsNone(self.decide(host="[::1]:5050", remote_addr="::1"))

    def test_cross_site_change_is_refused(self):
        self.assertEqual(self.decide(method="POST", origin="https://evil.example")[0], 403)
        self.assertEqual(self.decide(method="DELETE", origin="null")[0], 403)

    def test_dns_rebinding_host_is_refused(self):
        self.assertEqual(self.decide(host="evil.example:5050")[0], 403)

    def test_remote_without_password_is_refused(self):
        status, reason = self.decide(remote_addr="192.168.1.50", host="192.168.1.10:5050")
        self.assertEqual(status, 403)
        self.assertIn("password", reason)

    def test_remote_with_password_must_log_in(self):
        remote = dict(remote_addr="192.168.1.50", host="mini-pc:5050", password_set=True)
        self.assertEqual(self.decide(**remote)[0], 401)
        self.assertIsNone(self.decide(logged_in=True, **remote))
        self.assertIsNone(self.decide(path="/login", **remote))
        self.assertIsNone(self.decide(path="/static/style.css", **remote))

    def test_login_page_is_still_origin_checked(self):
        remote = dict(remote_addr="192.168.1.50", host="mini-pc:5050", password_set=True)
        self.assertEqual(self.decide(method="POST", path="/login", origin="https://evil.example", **remote)[0], 403)
        self.assertIsNone(self.decide(method="POST", path="/login", origin="http://mini-pc:5050", **remote))


class AccessThroughFlask(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        for name, value in (("STATE_PATH", os.path.join(self.tmp.name, "state.json")),
                            ("CONFIGS_DIR", self.tmp.name)):
            patcher = mock.patch.object(app_module, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.client = app_module.app.test_client()

    def test_cross_site_settings_write_is_refused(self):
        r = self.client.post("/api/settings", data='{"binary_path": "/bin/sh"}',
                             headers={"Origin": "https://evil.example", "Content-Type": "text/plain"})
        self.assertEqual(r.status_code, 403)
        self.assertEqual(app_module.load_state()["binary_path"], "rtl_airband")

    def test_password_is_stored_hashed_and_never_returned(self):
        self.assertEqual(self.client.post("/api/settings", json={"password": "hunter2pass"}).status_code, 200)
        state = app_module.load_state()
        self.assertNotIn("hunter2pass", str(state))
        self.assertTrue(security.password_matches(state, "hunter2pass"))
        settings = self.client.get("/api/settings").get_json()
        self.assertTrue(settings["password_set"])
        self.assertNotIn("password_hash", settings)

    def test_short_password_is_rejected(self):
        self.assertEqual(self.client.post("/api/settings", json={"password": "abc"}).status_code, 400)

    def test_remote_login_flow(self):
        self.client.post("/api/settings", json={"password": "hunter2pass"})
        remote = self.client.application.test_client()
        self.assertEqual(remote.get("/api/settings", environ_base=REMOTE).status_code, 401)
        self.assertEqual(remote.get("/", environ_base=REMOTE).status_code, 302)
        with mock.patch.object(security, "FAILED_LOGIN_DELAY", 0):
            self.assertEqual(remote.post("/login", data={"password": "wrong"}, environ_base=REMOTE).status_code, 401)
        self.assertEqual(remote.post("/login", data={"password": "hunter2pass"}, environ_base=REMOTE).status_code, 302)
        self.assertEqual(remote.get("/api/settings", environ_base=REMOTE).status_code, 200)
        remote.get("/logout", environ_base=REMOTE)
        self.assertEqual(remote.get("/api/settings", environ_base=REMOTE).status_code, 401)

    def test_removing_the_password_locks_remote_devices_out(self):
        self.client.post("/api/settings", json={"password": "hunter2pass"})
        self.client.post("/api/settings", json={"password": ""})
        self.assertFalse(self.client.get("/api/settings").get_json()["password_set"])
        self.assertEqual(self.client.get("/api/settings", environ_base=REMOTE).status_code, 403)

    def test_login_page_works_when_started_from_another_folder(self):
        here = os.getcwd()
        os.chdir(self.tmp.name)
        self.addCleanup(os.chdir, here)
        r = self.client.get("/login")
        self.assertEqual(r.status_code, 200)
        self.assertIn(b'name="password"', r.data)


if __name__ == "__main__":
    unittest.main()
