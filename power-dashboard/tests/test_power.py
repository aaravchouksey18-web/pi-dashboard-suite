import importlib.util
import io
import json
import os
import secrets
import stat
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

spec = importlib.util.spec_from_file_location("powerdash", Path(__file__).resolve().parents[1] / "power-dash.py")
app = importlib.util.module_from_spec(spec)
spec.loader.exec_module(app)


class PowerTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        path = Path(tmp.name) / "token"
        m = patch.object(app, "TOKEN_FILE", path)
        m.start()
        self.addCleanup(m.stop)
        app.ensure_token()
        self.token = app.read_token()
        self.exec = patch.object(app.subprocess, "run")
        self.run = self.exec.start()
        self.addCleanup(self.exec.stop)

    def request(self, path="/api/restart", payload=None, method="POST", raw=None, **headers):
        h = object.__new__(app.Handler)
        body = raw if raw is not None else json.dumps(payload).encode()
        h.headers = {"Authorization": "Bearer " + self.token, "Host": "localhost",
                     "Content-Type": "application/json", "Content-Length": str(len(body)), **headers}
        h.path = path
        h.rfile = io.BytesIO(body)
        h._json = lambda obj, code=200: (code, obj)
        return getattr(h, "do_" + method)()

    def test_token_created_private_and_preserved(self):
        self.assertEqual(stat.S_IMODE(app.TOKEN_FILE.stat().st_mode), 0o600)
        self.assertGreaterEqual(len(self.token), 32)
        app.ensure_token()
        self.assertEqual(self.token, app.read_token())

    def test_missing_token_fails_closed(self):
        app.TOKEN_FILE.unlink()
        self.assertEqual(self.request(Authorization="Bearer ")[0],401)
        self.run.assert_not_called()

    def test_wrong_permissions_fail_closed(self):
        app.TOKEN_FILE.chmod(0o644)
        self.assertEqual(self.request(payload={"action":"reboot"})[0],401)
        self.run.assert_not_called()

    def test_unauthorized_status(self):
        self.assertEqual(self.request("/api/status", method="GET", Authorization="")[0],401)

    def test_missing_action_is_never_a_reboot(self):
        with patch.object(app, "POWER_ENABLED", True):
            self.assertEqual(self.request(payload={})[0],400)
            self.assertEqual(self.request(raw=b"not JSON")[0],400)
        self.run.assert_not_called()

    def test_controls_disabled(self):
        with patch.object(app, "POWER_ENABLED", False):
            self.assertEqual(self.request(payload={"action":"shutdown"})[0],403)
        self.run.assert_not_called()

    def test_origin_media_type_and_size(self):
        body = {"action":"reboot"}
        self.assertEqual(self.request(payload=body, Origin="https://example.invalid")[0],403)
        self.assertEqual(self.request(payload=body, **{"Content-Type":"text/plain"})[0],415)
        self.assertEqual(self.request(raw=b"x"*2049)[0],400)
        self.run.assert_not_called()

    def test_get_never_performs_actions(self):
        self.assertEqual(self.request(method="GET")[0],404)
        self.run.assert_not_called()

    def test_container_denied_by_default(self):
        with patch.object(app, "ALLOWED_CONTAINERS", frozenset()):
            self.assertEqual(self.request("/api/docker/restart", {"name":"lab"})[0],403)
            self.assertEqual(self.request("/api/docker/restart", {"name":"-bad"})[0],400)
        self.run.assert_not_called()

    def test_permitted_container_uses_fixed_argv(self):
        with patch.object(app, "ALLOWED_CONTAINERS", {"lab"}):
            self.assertEqual(self.request("/api/docker/restart", {"name":"lab"})[0],200)
        self.assertEqual(self.run.call_args.args[0],["docker","restart","lab"])

    def test_power_command_is_mocked(self):
        with patch.object(app, "POWER_ENABLED", True):
            self.assertEqual(self.request(payload={"action":"reboot"}, Origin="http://localhost")[0],200)
        self.assertEqual(self.run.call_args.args[0],["sudo","-n","/usr/sbin/shutdown","-r","now"])
