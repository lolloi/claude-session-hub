"""The local server answers only requests addressed to this computer."""

import http.client
import os
import threading
import unittest

from claude_session_hub.fsutil import TempDir
from claude_session_hub.server import serve


class ServerTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = TempDir()
        cls.saved = dict(os.environ)
        os.environ.update({
            "CLAUDE_SESSION_HUB_DESKTOP_DIR": os.path.join(cls.tmp.name, "none"),
            "CLAUDE_SESSION_HUB_PROJECTS_DIR": os.path.join(cls.tmp.name, "projects"),
            "CLAUDE_SESSION_HUB_CACHE": os.path.join(cls.tmp.name, "cache.json"),
        })
        cls.httpd = serve(0, scan=False)
        cls.port = cls.httpd.server_address[1]
        threading.Thread(target=cls.httpd.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown()
        cls.httpd.server_close()
        os.environ.clear()
        os.environ.update(cls.saved)
        cls.tmp.cleanup()

    def get(self, path, host=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        conn.request("GET", path, headers={"Host": host or f"127.0.0.1:{self.port}"})
        res = conn.getresponse()
        body = res.read()
        conn.close()
        return res.status, res, body

    def test_page_and_api(self):
        self.assertEqual(self.get("/")[0], 200)
        self.assertEqual(self.get("/api/snapshot", host=f"localhost:{self.port}")[0], 200)

    def test_light_sessions_endpoint(self):
        import json

        status, _, body = self.get("/api/sessions")
        self.assertEqual(status, 200)
        data = json.loads(body)
        self.assertEqual(set(data), {"generated_at", "sessions", "waiting"})
        self.assertEqual(self.get("/api/sessions", host=f"evil.example:{self.port}")[0], 403)

    def test_other_host_names_are_refused(self):
        # DNS rebinding: a site pointing its own name at 127.0.0.1.
        self.assertEqual(self.get("/api/snapshot", host=f"evil.example:{self.port}")[0], 403)
        self.assertEqual(self.get("/", host="evil.example")[0], 403)

    def test_only_known_files(self):
        self.assertEqual(self.get("/../../etc/passwd")[0], 404)
        self.assertEqual(self.get("/api/note?session=nope")[0], 404)

    def test_security_headers(self):
        _, res, _ = self.get("/")
        self.assertEqual(res.getheader("X-Frame-Options"), "DENY")
        self.assertIn("default-src 'self'", res.getheader("Content-Security-Policy"))


if __name__ == "__main__":
    unittest.main()
