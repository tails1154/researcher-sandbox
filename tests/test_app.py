import json
import inspect
import subprocess
import unittest
from unittest.mock import patch

import app


class HarnessTests(unittest.TestCase):
    def test_paths_allow_agent_root_and_block_escape(self):
        self.assertEqual(str(app.safe_path("journal.md")), "/home/agent/journal.md")
        self.assertEqual(str(app.safe_path("/home/agent/journal.md")), "/home/agent/journal.md")
        with self.assertRaises(ValueError):
            app.safe_path("../outside")
        with self.assertRaises(ValueError):
            app.safe_path("/tmp/outside")

    def test_required_tools_exist(self):
        names = {item["function"]["name"] for item in app.TOOLS}
        self.assertTrue({"shell", "web_search", "wikipedia", "install_package", "poll", "create_file", "write_file", "patch_file", "delete_file"} <= names)

    @patch("app.subprocess.run")
    def test_shell_uses_docker_exec_not_compose_service_exec(self, run):
        run.return_value = subprocess.CompletedProcess([], 0, "ok", "")
        app.tool_shell("printf ok")
        command = run.call_args.args[0]
        self.assertEqual(command[:2], ["docker", "exec"])
        self.assertNotIn("compose", command)
        self.assertIn("researcher-agent", command)

    def test_websocket_text_frame(self):
        frame = app.websocket_frame("hello")
        self.assertEqual(frame[:2], bytes([0x81, 5]))
        self.assertEqual(frame[2:], b"hello")
        large = app.websocket_frame("x" * 126)
        self.assertEqual(large[:2], bytes([0x81, 126]))
        self.assertEqual(int.from_bytes(large[2:4], "big"), 126)

    def test_ui_uses_websocket_and_not_polling(self):
        self.assertIn("new WebSocket", app.HTML)
        self.assertNotIn("fetch('/events", app.HTML)
        self.assertIn("loadFiles", app.HTML)
        self.assertIn("TOOL CALL", app.HTML)

    def test_reset_flag_exists(self):
        self.assertIn('add_argument("--reset",action="store_true")', inspect.getsource(app.main))

    @patch("app.docker_exec")
    def test_file_browser_is_container_backed(self, docker_exec):
        docker_exec.return_value = subprocess.CompletedProcess([], 0, '{"path":"","directory":true,"entries":[]}', "")
        result = app.browse_files("")
        self.assertTrue(result["directory"])
        command = docker_exec.call_args.args
        self.assertEqual(command[:3], ("-u", "agent", "researcher-agent"))

    @patch("app.subprocess.run")
    def test_tool_log_is_jsonl_payload(self, run):
        run.return_value = subprocess.CompletedProcess([], 0, b"", b"")
        app.persist_tool_log("shell", {"command": "true"}, {"returncode": 0})
        payload = run.call_args.kwargs["input"].decode()
        record = json.loads(payload)
        self.assertEqual(record["tool"], "shell")
        self.assertEqual(record["result"]["returncode"], 0)

    @patch("app.urllib.request.urlopen")
    def test_web_search_uses_keyless_purili_provider(self, urlopen):
        class Response:
            def read(self):
                return b'{"results":[{"title":"Example","url":"https://example.com","description":"A result"}]}'
        urlopen.return_value = Response()
        result = app.web_search("test query")
        request = urlopen.call_args.args[0]
        self.assertIn("puri.li/api/search", request.full_url)
        self.assertIn("test+query", request.full_url)
        self.assertIn("Purili", result)


if __name__ == "__main__":
    unittest.main()
