import io
import json
import unittest
from contextlib import redirect_stdout
from unittest.mock import patch

from preview_dashboard import create_preview_app, emit, main, populate_fake_data, seed_log_history
from web import bot_state


class PreviewTest(unittest.TestCase):
    def setUp(self):
        populate_fake_data(7270)
        seed_log_history()
        self.client = create_preview_app().test_client()
        self.addCleanup(bot_state.reset)

    def settings(self, client=None):
        response = (client or self.client).get("/api/settings")
        self.assertEqual(response.status_code, 200)
        return {
            item["key"]: item["value"]
            for section in response.json
            for item in section["keys"]
        }

    def test_pages_and_assets(self):
        for path in ("/", "/settings"):
            with self.subTest(path=path):
                with self.client.get(path) as response:
                    self.assertEqual(response.status_code, 200)
                    self.assertIn(b"Stydis Dashboard Preview", response.data)
        for name in ("app.js", "settings.js", "style.css"):
            with self.subTest(name=name):
                with self.client.get("/static/" + name) as response:
                    self.assertEqual(response.status_code, 200)
                    self.assertTrue(response.data)

    def test_status_and_recent_logs_are_seeded(self):
        status = self.client.get("/api/status")
        self.assertEqual(status.status_code, 200)
        self.assertEqual(status.json["state"], "farming")

        logs = self.client.get("/api/logs?lines=3")
        self.assertEqual(logs.status_code, 200)
        self.assertEqual(len(logs.json["lines"]), 3)
        self.assertGreaterEqual(logs.json["last_seq"], 3)
        self.assertIsNone(logs.json["log_file"])

    def test_log_stream_sends_new_line_after_cursor(self):
        cursor = self.client.get("/api/logs").json["last_seq"]
        emit("INFO", "preview", "sample stream update")

        with self.client.get(f"/api/logs/stream?after={cursor}", buffered=False) as response:
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.mimetype, "text/event-stream")
            chunks = iter(response.response)
            self.assertTrue(next(chunks).startswith(b"retry:"))
            frame = next(chunks)
            self.assertTrue(frame.endswith(b"\n\n"))
            event_id, event_data = frame.removesuffix(b"\n\n").splitlines()
            self.assertEqual(event_id, f"id: {cursor + 1}".encode())
            self.assertIn("sample stream update", json.loads(event_data.removeprefix(b"data: "))["line"])

    def test_valid_settings_survive_reload_only_for_current_preview(self):
        key = "reply_timeout_seconds"
        default = self.settings()[key]
        response = self.client.post("/api/settings", json={key: 12})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json["applied"], [key])
        self.assertEqual(self.settings()[key], 12)
        self.assertEqual(self.settings(create_preview_app().test_client())[key], default)

    def test_mixed_settings_request_is_rejected_without_partial_change(self):
        key = "reply_timeout_seconds"
        default = self.settings()[key]
        for invalid in ({"token": "demo-value"}, {"dashboard.port": 0}):
            with self.subTest(invalid=invalid):
                response = self.client.post("/api/settings", json={key: 12, **invalid})
                self.assertEqual(response.status_code, 400)
                self.assertEqual(self.settings()[key], default)
        self.assertNotIn("token", self.settings())

    def test_preview_accepts_only_loopback_host_headers(self):
        self.assertEqual(self.client.get("/", headers={"Host": "127.0.0.1:7270"}).status_code, 200)
        self.assertEqual(self.client.get("/api/status", headers={"Host": "preview.invalid"}).status_code, 400)

    def test_cli_binds_to_loopback_without_opening_browser(self):
        with (
            patch("preview_dashboard._make_server") as make_server,
            patch("preview_dashboard.threading.Thread"),
            patch("preview_dashboard.webbrowser.open") as open_browser,
            redirect_stdout(io.StringIO()),
        ):
            self.assertEqual(main(["--port", "8080", "--no-browser"]), 0)
        self.assertEqual(make_server.call_args.args[:2], ("127.0.0.1", 8080))
        make_server.return_value.server_close.assert_called_once()
        open_browser.assert_not_called()


if __name__ == "__main__":
    unittest.main()
