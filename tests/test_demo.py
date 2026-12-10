import json
import threading
import unittest
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path

import app


class DemoAppTestCase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        app.configure_data_dir(app.APP_DIR / "samples")
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), app.DemoHandler)
        cls.port = cls.server.server_address[1]
        cls.base_url = f"http://127.0.0.1:{cls.port}"
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        cls.thread.join(timeout=5)

    def _get(self, path: str):
        with urllib.request.urlopen(f"{self.base_url}{path}", timeout=15) as resp:
            return resp.status, resp.headers, resp.read()

    def test_bundled_samples_solve_accurately(self):
        self.assertGreaterEqual(len(app._SAMPLES), 5)
        for sample in app._SAMPLES:
            result = app.solve_captcha(
                app.DATA_DIR / sample["file"],
                ground_truth=sample["answer"],
            )
            self.assertTrue(result["ok"])
            self.assertEqual(result["pred"], sample["answer"])
            self.assertTrue(result["is_correct"])
            self.assertEqual(len(result["db"]), 2)
            self.assertEqual(len(result["ds"]), 2)

    def test_health_and_samples_endpoints(self):
        status, _, body = self._get("/api/health")
        self.assertEqual(status, 200)
        health = json.loads(body.decode("utf-8"))
        self.assertTrue(health["ok"])
        self.assertEqual(health["samples"], len(app._SAMPLES))

        status, _, body = self._get("/api/samples")
        self.assertEqual(status, 200)
        payload = json.loads(body.decode("utf-8"))
        self.assertTrue(payload["ok"])
        self.assertEqual(len(payload["samples"]), len(app._SAMPLES))

    def test_index_and_fonts_served(self):
        status, headers, body = self._get("/")
        self.assertEqual(status, 200)
        self.assertIn("text/html", headers.get("Content-Type", ""))
        self.assertIn(b"BeVietnamPro", body)

        for fname in app.FONT_FILES:
            status, headers, data = self._get(f"/fonts/{fname}")
            self.assertEqual(status, 200)
            self.assertEqual(headers.get("Content-Type"), "font/ttf")
            self.assertGreater(len(data), 50_000)

    def test_media_and_solve_endpoints(self):
        first = app._SAMPLES[0]
        status, headers, media = self._get(f"/media/{first['file']}")
        self.assertEqual(status, 200)
        self.assertEqual(headers.get("Content-Type"), "image/gif")
        self.assertTrue(media.startswith(b"GIF8"))

        status, _, body = self._get(f"/api/solve?file={first['file']}")
        self.assertEqual(status, 200)
        res = json.loads(body.decode("utf-8"))
        self.assertTrue(res["ok"])
        self.assertEqual(res["pred"], first["answer"])

    def test_solve_upload_endpoint(self):
        first = app._SAMPLES[0]
        gif_bytes = (app.DATA_DIR / first["file"]).read_bytes()
        req = urllib.request.Request(
            f"{self.base_url}/api/solve_upload",
            data=gif_bytes,
            method="POST",
            headers={"Content-Type": "image/gif"},
        )
        with urllib.request.urlopen(req, timeout=15) as resp:
            self.assertEqual(resp.status, 200)
            res = json.loads(resp.read().decode("utf-8"))
        self.assertTrue(res["ok"])
        self.assertEqual(res["pred"], first["answer"])

        empty_req = urllib.request.Request(
            f"{self.base_url}/api/solve_upload",
            data=b"",
            method="POST",
            headers={"Content-Length": "0"},
        )
        with self.assertRaises(urllib.error.HTTPError) as ctx:
            urllib.request.urlopen(empty_req, timeout=5)
        self.assertEqual(ctx.exception.code, 400)

    def test_not_found_and_traversal_blocked(self):
        for bad_path in [
            "/api/solve?file=../app.py",
            "/fonts/../app.py",
            "/media/nonexistent.gif",
            "/unknown-route",
        ]:
            with self.assertRaises(urllib.error.HTTPError) as ctx:
                self._get(bad_path)
            self.assertEqual(ctx.exception.code, 404)

    def test_cli_parse_args(self):
        args = app.parse_args(
            ["--host", "0.0.0.0", "--port", "9090", "--data-dir", "./samples", "--open"]
        )
        self.assertEqual(args.host, "0.0.0.0")
        self.assertEqual(args.port, 9090)
        self.assertEqual(args.data_dir, Path("./samples"))
        self.assertTrue(args.open)


if __name__ == "__main__":
    unittest.main()
