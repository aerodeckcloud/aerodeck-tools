"""Deploy, status, logs, and a rollback that waits for confirmation."""

from __future__ import annotations

import io
import json
import subprocess
import sys
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

PACKAGE_ROOT = Path(__file__).resolve().parents[1]
SCRIPT = PACKAGE_ROOT / "scripts" / "aerodeck_mcp.py"
if str(PACKAGE_ROOT) not in sys.path:
    sys.path.insert(0, str(PACKAGE_ROOT))

from aerodeck_mcp.client import HttpControlPlane, LinkedRepository, MockControlPlane, ToolFailure  # noqa: E402
from aerodeck_mcp.config import ServerConfig  # noqa: E402
from aerodeck_mcp.server import McpServer, run_stdio  # noqa: E402
from aerodeck_mcp.tools import call_tool  # noqa: E402


SECRET = "adk_test-credential-value"


def _message(method: str, request_id: int | None = None, params: dict | None = None) -> dict:
    payload: dict = {"jsonrpc": "2.0", "method": method}
    if request_id is not None:
        payload["id"] = request_id
    if params is not None:
        payload["params"] = params
    return payload


class ToolBehaviorTest(unittest.TestCase):
    def setUp(self) -> None:
        self.api = MockControlPlane()
        self.server = McpServer(
            ServerConfig(api_url=None, credential=SECRET, mock=True),
            self.api,
        )

    def test_deploy_returns_phase_and_url_and_status_reads_them(self) -> None:
        created = call_tool(
            "deploy",
            {"repo_url": "https://github.com/acme/app"},
            self.api,
        )
        self.assertEqual(created["phase"], "queued")
        self.assertIn(created["deployment_id"], created["url"])
        self.assertNotIn(SECRET, json.dumps(created))
        status = call_tool("status", {"deployment_id": created["deployment_id"]}, self.api)
        self.assertEqual(status["phase"], "queued")
        self.assertEqual(status["url"], created["url"])

    def test_logs_do_not_include_the_credential(self) -> None:
        created = call_tool("deploy", {"repo_url": "https://github.com/acme/app"}, self.api)
        logs = call_tool("logs", {"deployment_id": created["deployment_id"]}, self.api)
        self.assertIn("Done", logs["lines"])
        self.assertNotIn(SECRET, json.dumps(logs))

    def test_rollback_without_confirm_does_not_create_a_deployment(self) -> None:
        created = call_tool("deploy", {"repo_url": "https://github.com/acme/app"}, self.api)
        before = set(self.api._rows)
        answer = call_tool(
            "rollback",
            {"deployment_id": created["deployment_id"]},
            self.api,
        )
        self.assertTrue(answer["confirmation_required"])
        self.assertEqual(set(self.api._rows), before)
        confirmed = call_tool(
            "rollback",
            {"deployment_id": created["deployment_id"], "confirm": True},
            self.api,
        )
        self.assertEqual(confirmed["phase"], "queued")
        self.assertNotEqual(confirmed["deployment_id"], created["deployment_id"])

    def test_stdio_lists_tools_and_hides_the_credential(self) -> None:
        requests = "\n".join(
            [
                json.dumps(_message("initialize", 1, {"protocolVersion": "2025-03-26"})),
                json.dumps(_message("notifications/initialized")),
                json.dumps(_message("tools/list", 2)),
                json.dumps(
                    _message(
                        "tools/call",
                        3,
                        {"name": "deploy", "arguments": {"repo_url": "https://github.com/acme/app"}},
                    )
                ),
            ]
        )
        stdout = io.StringIO()
        stderr = io.StringIO()
        code = run_stdio(
            ["mcp"],
            env={"AERODECK_TOKEN": SECRET},
            stdin=io.StringIO(requests + "\n"),
            stdout=stdout,
            stderr=stderr,
            api=self.api,
        )
        self.assertEqual(code, 0)
        self.assertEqual(stderr.getvalue(), "")
        self.assertNotIn(SECRET, stdout.getvalue())
        lines = [json.loads(line) for line in stdout.getvalue().splitlines() if line.strip()]
        names = [tool["name"] for tool in lines[1]["result"]["tools"]]
        self.assertEqual(names, ["deploy", "status", "logs", "rollback"])
        body = json.loads(lines[2]["result"]["content"][0]["text"])
        self.assertEqual(body["phase"], "queued")
        self.assertTrue(body["url"].startswith("http://"))

    def test_missing_credential_exits_without_printing_a_value(self) -> None:
        stderr = io.StringIO()
        code = run_stdio(
            ["mcp"],
            env={"AERODECK_API_URL": "https://api.example"},
            stdin=io.StringIO(""),
            stdout=io.StringIO(),
            stderr=stderr,
        )
        self.assertNotEqual(code, 0)
        self.assertIn("Missing AeroDeck API token", stderr.getvalue())
        self.assertNotIn(SECRET, stderr.getvalue())


class HttpControlPlaneTest(unittest.TestCase):
    def test_a_live_deploy_requires_a_project_and_an_environment(self) -> None:
        api = HttpControlPlane(ServerConfig(api_url="http://127.0.0.1:9", credential=SECRET, mock=False))
        with self.assertRaises(ToolFailure) as caught:
            api.deploy("https://github.com/acme/app", None, None)
        self.assertIn("project_id and environment_id", caught.exception.message)

    def test_deploy_drafts_scans_and_launches(self) -> None:
        seen: list[tuple[str, str, bytes]] = []

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self) -> None:  # noqa: N802
                length = int(self.headers.get("Content-Length", "0"))
                raw = self.rfile.read(length)
                seen.append((self.path, self.headers.get("Authorization", ""), raw))
                if self.path == "/api/v1/deployments/draft":
                    code, payload = 201, {"deployment": {"id": "dep-1", "status": "draft"}}
                elif self.path == "/api/v1/deployments/dep-1/security/scan":
                    code, payload = 200, {"outcome": "no_manifest"}
                elif self.path == "/api/v1/deployments/dep-1/launch":
                    code, payload = 202, {"id": "dep-1", "status": "queued"}
                else:
                    self.send_response(404)
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                body = json.dumps(payload).encode("utf-8")
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, format: str, *args: object) -> None:
                return

        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            port = server.server_address[1]
            api = HttpControlPlane(
                ServerConfig(api_url=f"http://127.0.0.1:{port}", credential=SECRET, mock=False)
            )
            view = api.deploy("https://github.com/acme/app", "project-1", "environment-1")
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=2)
        self.assertEqual(
            [path for path, _, _ in seen],
            [
                "/api/v1/deployments/draft",
                "/api/v1/deployments/dep-1/security/scan",
                "/api/v1/deployments/dep-1/launch",
            ],
        )
        self.assertTrue(all(authorization == f"Bearer {SECRET}" for _, authorization, _ in seen))
        launch = json.loads(seen[2][2])
        self.assertEqual(launch["project_id"], "project-1")
        self.assertEqual(launch["environment_id"], "environment-1")
        self.assertEqual(launch["plan"]["step"], "launch")
        self.assertEqual(launch["plan"]["blueprint"]["build"]["port"], 8000)
        self.assertEqual(view.phase, "queued")
        self.assertTrue(view.url.endswith("/api/v1/deployments/dep-1"))
        self.assertNotIn(SECRET, view.url)

    def test_scan_findings_discard_the_draft(self) -> None:
        seen: list[str] = []

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self) -> None:  # noqa: N802
                length = int(self.headers.get("Content-Length", "0"))
                self.rfile.read(length)
                seen.append(self.path)
                if self.path.endswith("/security/scan"):
                    payload = {"outcome": "findings"}
                elif self.path.endswith("/discard"):
                    self.send_response(204)
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                else:
                    payload = {"deployment": {"id": "dep-1", "status": "draft"}}
                body = json.dumps(payload).encode("utf-8")
                self.send_response(201 if self.path.endswith("/draft") else 200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, format: str, *args: object) -> None:
                return

        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            port = server.server_address[1]
            api = HttpControlPlane(
                ServerConfig(api_url=f"http://127.0.0.1:{port}", credential=SECRET, mock=False)
            )
            with self.assertRaises(ToolFailure) as caught:
                api.deploy("https://github.com/acme/app", "project-1", "environment-1")
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=2)
        self.assertIn("acknowledged", caught.exception.message)
        self.assertNotIn("could not be discarded", caught.exception.message)
        self.assertEqual(seen[-1], "/api/v1/deployments/dep-1/discard")
        self.assertNotIn("/api/v1/deployments/dep-1/launch", seen)

    def test_a_failed_discard_keeps_the_scan_error(self) -> None:
        class Handler(BaseHTTPRequestHandler):
            def do_POST(self) -> None:  # noqa: N802
                length = int(self.headers.get("Content-Length", "0"))
                self.rfile.read(length)
                if self.path.endswith("/security/scan"):
                    payload = {"outcome": "findings"}
                    status = 200
                elif self.path.endswith("/discard"):
                    payload = {"detail": "draft delete failed"}
                    status = 500
                else:
                    payload = {"deployment": {"id": "dep-1", "status": "draft"}}
                    status = 201
                body = json.dumps(payload).encode("utf-8")
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, format: str, *args: object) -> None:
                return

        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            port = server.server_address[1]
            api = HttpControlPlane(
                ServerConfig(api_url=f"http://127.0.0.1:{port}", credential=SECRET, mock=False)
            )
            with self.assertRaises(ToolFailure) as caught:
                api.deploy("https://github.com/acme/app", "project-1", "environment-1")
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=2)
        self.assertIn("acknowledged", caught.exception.message)
        self.assertIn("could not be discarded", caught.exception.message)

    def test_linked_repository_is_not_returned_as_a_deployment(self) -> None:
        class Handler(BaseHTTPRequestHandler):
            def do_POST(self) -> None:  # noqa: N802
                length = int(self.headers.get("Content-Length", "0"))
                self.rfile.read(length)
                body = json.dumps(
                    {
                        "id": "group-1",
                        "name": "app",
                        "repo_url": "https://github.com/acme/app",
                        "organization_id": "org-1",
                    }
                ).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, format: str, *args: object) -> None:
                return

        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            port = server.server_address[1]
            api = HttpControlPlane(
                ServerConfig(api_url=f"http://127.0.0.1:{port}", credential=SECRET, mock=False)
            )
            view = api.deploy("https://github.com/acme/app", "project-1", "environment-1")
            answer = call_tool(
                "deploy",
                {
                    "repo_url": "https://github.com/acme/app",
                    "project_id": "project-1",
                    "environment_id": "environment-1",
                },
                api,
            )
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=2)
        self.assertIsInstance(view, LinkedRepository)
        self.assertTrue(answer["linked"])
        self.assertNotIn("deployment_id", answer)
        self.assertNotIn("group-1", json.dumps(answer))
        self.assertNotIn("/api/v1/deployments/", json.dumps(answer))

    def test_deployment_id_with_a_space_does_not_escape_the_path(self) -> None:
        seen: list[str] = []

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self) -> None:  # noqa: N802
                seen.append(self.path)
                self.send_response(404)
                self.send_header("Content-Length", "0")
                self.end_headers()

            def log_message(self, format: str, *args: object) -> None:
                return

        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            port = server.server_address[1]
            api = HttpControlPlane(
                ServerConfig(api_url=f"http://127.0.0.1:{port}", credential=SECRET, mock=False)
            )
            with self.assertRaises(ToolFailure):
                api.status("not a uuid")
            mcp = McpServer(
                ServerConfig(api_url=f"http://127.0.0.1:{port}", credential=SECRET, mock=False),
                api,
            )
            response = mcp.handle_message(
                _message(
                    "tools/call",
                    1,
                    {"name": "status", "arguments": {"deployment_id": "bad\nid"}},
                )
            )
            follow_up = mcp.handle_message(_message("ping", 2))
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=2)
        self.assertEqual(seen[0], "/api/v1/deployments/not%20a%20uuid")
        self.assertEqual(seen[1], "/api/v1/deployments/bad%0Aid")
        self.assertNotIn("\n", seen[1])
        self.assertTrue(response["result"]["isError"])
        self.assertEqual(follow_up["result"], {})


class ScriptTest(unittest.TestCase):
    def test_script_handshake(self) -> None:
        completed = subprocess.run(
            [sys.executable, str(SCRIPT), "mcp"],
            input=json.dumps(_message("tools/list", 1)) + "\n",
            text=True,
            capture_output=True,
            env={"AERODECK_TOKEN": SECRET, "PATH": "/usr/bin"},
            check=False,
        )
        self.assertEqual(completed.returncode, 0, completed.stderr)
        self.assertNotIn(SECRET, completed.stdout)
        self.assertNotIn(SECRET, completed.stderr)
        payload = json.loads(completed.stdout.strip())
        names = [tool["name"] for tool in payload["result"]["tools"]]
        self.assertEqual(names, ["deploy", "status", "logs", "rollback"])

    def test_an_unexpected_tool_error_does_not_end_the_process(self) -> None:
        class Boom:
            def status(self, deployment_id: str) -> None:
                raise RuntimeError("boom")

        requests = "\n".join(
            [
                json.dumps(
                    _message("tools/call", 1, {"name": "status", "arguments": {"deployment_id": "dep-1"}})
                ),
                json.dumps(_message("ping", 2)),
            ]
        )
        stdout = io.StringIO()
        code = run_stdio(
            ["mcp"],
            env={"AERODECK_TOKEN": SECRET},
            stdin=io.StringIO(requests + "\n"),
            stdout=stdout,
            stderr=io.StringIO(),
            api=Boom(),  # type: ignore[arg-type]
        )
        self.assertEqual(code, 0)
        self.assertNotIn("boom", stdout.getvalue())
        self.assertNotIn(SECRET, stdout.getvalue())
        lines = [json.loads(line) for line in stdout.getvalue().splitlines() if line.strip()]
        self.assertEqual(lines[0]["error"]["message"], "Internal error")
        self.assertEqual(lines[1]["result"], {})


if __name__ == "__main__":
    unittest.main()
