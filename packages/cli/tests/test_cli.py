"""Login saves a credential, and deploy streams logs until LIVE or failure."""

from __future__ import annotations

import io
import json
import os
import stat
import subprocess
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

PACKAGE_ROOT = Path(__file__).resolve().parents[1]
SCRIPT = PACKAGE_ROOT / "scripts" / "aerodeck"
if str(PACKAGE_ROOT) not in sys.path:
    sys.path.insert(0, str(PACKAGE_ROOT))

from aerodeck_cli.blueprint import read_launch_spec  # noqa: E402
from aerodeck_cli.client import SCAN_TIMEOUT, HttpControlPlane, MockControlPlane  # noqa: E402
from aerodeck_cli.errors import CliError  # noqa: E402
from aerodeck_cli.command import FAILED, LIVE, LOGIN_HINT, NOT_LIVE, main  # noqa: E402
from aerodeck_cli.config import CliConfig  # noqa: E402
from aerodeck_cli.credentials import credential_path  # noqa: E402

SECRET = "adk_test-credential-value"
REPO = "https://github.com/acme/app"
PROJECT = "project-1"
ENVIRONMENT = "environment-1"


class RecordingPlane:
    def __init__(self, started: object) -> None:
        self.started = started
        self.repo: str | None = None
        self.lines: tuple[str, ...] = ()

    def deploy(self, repo_url: str, project_id: str | None, environment_id: str | None, spec: object = None) -> object:
        del project_id, environment_id, spec
        self.repo = repo_url
        return self.started

    def stream(self, deployment_id: str):
        del deployment_id
        yield from self.lines


def _repo(root: Path) -> None:
    (root / "Dockerfile").write_text("FROM scratch\n", encoding="utf-8")


def _live_args(directory: Path) -> list[str]:
    return [
        "deploy",
        "--repo",
        REPO,
        "--directory",
        str(directory),
        "--project-id",
        PROJECT,
        "--environment-id",
        ENVIRONMENT,
    ]


def _launch_server(logs: str, outcome: str = "no_manifest", discard_status: int = 204):
    seen: list[str] = []

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self) -> None:  # noqa: N802
            length = int(self.headers.get("Content-Length", "0"))
            self.rfile.read(length)
            seen.append(self.path)
            if self.path == "/api/v1/deployments/draft":
                body = json.dumps({"deployment": {"id": "dep-1", "status": "draft"}}).encode()
                self._json(201, body)
                return
            if self.path.endswith("/security/scan"):
                self._json(200, json.dumps({"outcome": outcome}).encode())
                return
            if self.path.endswith("/discard"):
                if discard_status == 204:
                    self.send_response(204)
                    self.end_headers()
                    return
                self._json(discard_status, json.dumps({"detail": "draft delete failed"}).encode())
                return
            if self.path.endswith("/launch"):
                self._json(202, json.dumps({"id": "dep-1", "status": "queued"}).encode())
                return
            self._json(404, b"{}")

        def do_GET(self) -> None:  # noqa: N802
            seen.append(self.path)
            raw = logs.encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def _json(self, status: int, body: bytes) -> None:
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
    return server, thread, seen


class LoginTest(unittest.TestCase):
    def test_login_saves_the_credential_and_does_not_print_it(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            stdout = io.StringIO()
            stderr = io.StringIO()
            code = main(
                ["login"],
                stdin=io.StringIO(SECRET + "\n"),
                stdout=stdout,
                stderr=stderr,
                home=home,
            )
            stored = credential_path(home)
            mode = stat.S_IMODE(stored.stat().st_mode)
            self.assertEqual(code, 0)
            self.assertEqual(stored.read_text(encoding="utf-8").strip(), SECRET)
            self.assertEqual(mode, 0o600)
            self.assertNotIn(SECRET, stdout.getvalue())
            self.assertNotIn(SECRET, stderr.getvalue())
            self.assertIn("Token saved", stdout.getvalue())

    def test_login_reads_one_line_and_does_not_wait_for_eof(self) -> None:
        class OneLine:
            def isatty(self) -> bool:
                return False

            def read(self) -> str:
                raise AssertionError("login waited for EOF")

            def readline(self) -> str:
                return SECRET + "\n"

        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            stdout = io.StringIO()
            stderr = io.StringIO()
            code = main(
                ["login"],
                stdin=OneLine(),
                stdout=stdout,
                stderr=stderr,
                home=home,
            )
            stored = credential_path(home).read_text(encoding="utf-8").strip()
            self.assertEqual(code, 0)
            self.assertEqual(stored, SECRET)
            self.assertNotIn(SECRET, stdout.getvalue())

    def test_deploy_without_a_credential_names_login(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            stdout = io.StringIO()
            stderr = io.StringIO()
            code = main(
                ["deploy", "--repo", REPO, "--directory", tmp],
                stdout=stdout,
                stderr=stderr,
                env={},
                home=Path(tmp) / "home",
            )
            self.assertEqual(code, 1)
            self.assertIn(LOGIN_HINT, stderr.getvalue())
            self.assertNotIn(SECRET, stdout.getvalue() + stderr.getvalue())


class DeployTest(unittest.TestCase):
    def test_mock_deploy_streams_until_live_and_hides_the_credential(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp)
            _repo(directory)
            stdout = io.StringIO()
            stderr = io.StringIO()
            code = main(
                ["deploy", "--repo", REPO, "--directory", str(directory)],
                stdout=stdout,
                stderr=stderr,
                env={"AERODECK_TOKEN": SECRET},
                home=directory / "home",
            )
            text = stdout.getvalue()
            self.assertEqual(code, 0, stderr.getvalue())
            self.assertLess(text.index("Inspected Dockerfile."), text.index("Done"))
            self.assertLess(text.index("Done"), text.index(LIVE))
            self.assertNotIn(SECRET, text)
            self.assertNotIn(SECRET, stderr.getvalue())
            self.assertEqual(stderr.getvalue(), "")

    def test_a_failed_deploy_exits_nonzero_and_prints_the_friendly_error(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp)
            _repo(directory)
            stdout = io.StringIO()
            stderr = io.StringIO()
            code = main(
                ["deploy", "--repo", REPO, "--directory", str(directory)],
                stdout=stdout,
                stderr=stderr,
                env={"AERODECK_TOKEN": SECRET},
                home=directory / "home",
                api=MockControlPlane(fail=True),
            )
            self.assertEqual(code, 1)
            self.assertIn("Provision failed:", stdout.getvalue())
            self.assertIn(FAILED, stderr.getvalue())
            self.assertNotIn(LIVE, stdout.getvalue())
            self.assertNotIn(SECRET, stdout.getvalue() + stderr.getvalue())

    def test_userinfo_in_the_repo_url_is_not_printed_or_sent(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp)
            _repo(directory)
            from aerodeck_cli.client import LinkedRepository

            planted = f"https://user:{SECRET}@github.com/acme/app.git"
            plane = RecordingPlane(started=LinkedRepository())
            stdout = io.StringIO()
            stderr = io.StringIO()
            code = main(
                ["deploy", "--repo", planted, "--directory", str(directory)],
                stdout=stdout,
                stderr=stderr,
                env={"AERODECK_TOKEN": SECRET},
                home=directory / "home",
                api=plane,  # type: ignore[arg-type]
            )
            self.assertEqual(code, 0, stderr.getvalue())
            self.assertEqual(plane.repo, REPO)
            self.assertNotIn(SECRET, stdout.getvalue() + stderr.getvalue())

    def test_http_launch_queues_provision_and_streams_until_live(self) -> None:
        server, thread, seen = _launch_server(
            "data: Environment provision finished.\n\ndata: Done\n\n"
        )
        try:
            port = server.server_address[1]
            config = CliConfig(api_url=f"http://127.0.0.1:{port}", credential=SECRET, mock=False)
            api = HttpControlPlane(config)
            with tempfile.TemporaryDirectory() as tmp:
                directory = Path(tmp)
                _repo(directory)
                stdout = io.StringIO()
                stderr = io.StringIO()
                code = main(
                    _live_args(directory),
                    stdout=stdout,
                    stderr=stderr,
                    env={"AERODECK_TOKEN": SECRET, "AERODECK_API_URL": config.api_url or ""},
                    home=directory / "home",
                    api=api,
                )
                self.assertEqual(code, 0, stderr.getvalue())
                self.assertIn(LIVE, stdout.getvalue())
                self.assertNotIn(SECRET, stdout.getvalue())
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=2)
        self.assertEqual(
            seen,
            [
                "/api/v1/deployments/draft",
                "/api/v1/deployments/dep-1/security/scan",
                "/api/v1/deployments/dep-1/launch",
                "/api/v1/deployments/dep-1/logs",
            ],
        )

    def test_done_without_the_success_line_is_still_live(self) -> None:
        server, thread, seen = _launch_server(
            "data: Queued environment provision...\n\ndata: Done\n\n"
        )
        try:
            port = server.server_address[1]
            api = HttpControlPlane(
                CliConfig(api_url=f"http://127.0.0.1:{port}", credential=SECRET, mock=False)
            )
            with tempfile.TemporaryDirectory() as tmp:
                directory = Path(tmp)
                _repo(directory)
                stdout = io.StringIO()
                stderr = io.StringIO()
                code = main(
                    _live_args(directory),
                    stdout=stdout,
                    stderr=stderr,
                    env={"AERODECK_TOKEN": SECRET},
                    home=directory / "home",
                    api=api,
                )
                self.assertEqual(code, 0, stderr.getvalue())
                self.assertIn(LIVE, stdout.getvalue())
                self.assertNotIn(NOT_LIVE, stderr.getvalue())
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=2)
        self.assertIn("/api/v1/deployments/dep-1/launch", seen)

    def test_the_empty_log_stub_is_not_live(self) -> None:
        server, thread, _seen = _launch_server(
            "data: Initializing Terraform...\n\n"
            "data: Provisioning K3s...\n\n"
            "data: Done\n\n"
        )
        try:
            port = server.server_address[1]
            api = HttpControlPlane(
                CliConfig(api_url=f"http://127.0.0.1:{port}", credential=SECRET, mock=False)
            )
            with tempfile.TemporaryDirectory() as tmp:
                directory = Path(tmp)
                _repo(directory)
                stdout = io.StringIO()
                stderr = io.StringIO()
                code = main(
                    _live_args(directory),
                    stdout=stdout,
                    stderr=stderr,
                    env={"AERODECK_TOKEN": SECRET, "AERODECK_API_URL": f"http://127.0.0.1:{port}"},
                    home=directory / "home",
                    api=api,
                )
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=2)
        self.assertEqual(code, 1)
        self.assertNotIn(LIVE, stdout.getvalue())
        self.assertIn(NOT_LIVE, stderr.getvalue())
        self.assertNotIn(SECRET, stdout.getvalue() + stderr.getvalue())

    def test_findings_stop_before_launch_and_the_draft_is_discarded(self) -> None:
        server, thread, seen = _launch_server("", outcome="findings")
        try:
            port = server.server_address[1]
            api = HttpControlPlane(
                CliConfig(api_url=f"http://127.0.0.1:{port}", credential=SECRET, mock=False)
            )
            with tempfile.TemporaryDirectory() as tmp:
                directory = Path(tmp)
                _repo(directory)
                stdout = io.StringIO()
                stderr = io.StringIO()
                code = main(
                    _live_args(directory),
                    stdout=stdout,
                    stderr=stderr,
                    env={"AERODECK_TOKEN": SECRET},
                    home=directory / "home",
                    api=api,
                )
                self.assertEqual(code, 1)
                self.assertIn("Dependency findings", stderr.getvalue())
                self.assertNotIn("could not be discarded", stderr.getvalue())
                self.assertNotIn(LIVE, stdout.getvalue())
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=2)
        self.assertEqual(
            seen,
            [
                "/api/v1/deployments/draft",
                "/api/v1/deployments/dep-1/security/scan",
                "/api/v1/deployments/dep-1/discard",
            ],
        )

    def test_a_failed_discard_keeps_the_scan_error(self) -> None:
        server, thread, seen = _launch_server("", outcome="findings", discard_status=500)
        try:
            port = server.server_address[1]
            api = HttpControlPlane(
                CliConfig(api_url=f"http://127.0.0.1:{port}", credential=SECRET, mock=False)
            )
            with tempfile.TemporaryDirectory() as tmp:
                directory = Path(tmp)
                _repo(directory)
                stdout = io.StringIO()
                stderr = io.StringIO()
                code = main(
                    _live_args(directory),
                    stdout=stdout,
                    stderr=stderr,
                    env={"AERODECK_TOKEN": SECRET},
                    home=directory / "home",
                    api=api,
                )
                self.assertEqual(code, 1)
                self.assertIn("Dependency findings", stderr.getvalue())
                self.assertIn("could not be discarded", stderr.getvalue())
                self.assertNotIn(LIVE, stdout.getvalue())
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=2)
        self.assertIn("/api/v1/deployments/dep-1/discard", seen)
        self.assertNotIn("/api/v1/deployments/dep-1/launch", seen)

    def test_a_live_deploy_without_a_target_does_not_call_the_control_plane(self) -> None:
        server, thread, seen = _launch_server("")
        try:
            port = server.server_address[1]
            api = HttpControlPlane(
                CliConfig(api_url=f"http://127.0.0.1:{port}", credential=SECRET, mock=False)
            )
            with tempfile.TemporaryDirectory() as tmp:
                directory = Path(tmp)
                _repo(directory)
                stdout = io.StringIO()
                stderr = io.StringIO()
                code = main(
                    ["deploy", "--repo", REPO, "--directory", str(directory)],
                    stdout=stdout,
                    stderr=stderr,
                    env={"AERODECK_TOKEN": SECRET},
                    home=directory / "home",
                    api=api,
                )
                self.assertEqual(code, 1)
                self.assertIn("--project-id", stderr.getvalue())
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=2)
        self.assertEqual(seen, [])

    def test_a_redirect_is_not_followed_and_the_secret_is_removed(self) -> None:
        seen: list[str] = []

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self) -> None:  # noqa: N802
                length = int(self.headers.get("Content-Length", "0"))
                self.rfile.read(length)
                seen.append(self.path)
                self.send_response(302)
                self.send_header("Location", f"/next?leak={SECRET}")
                body = json.dumps({"detail": f"nope {SECRET}"}).encode("utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_GET(self) -> None:  # noqa: N802
                seen.append(self.path)
                self.send_response(204)
                self.end_headers()

            def log_message(self, format: str, *args: object) -> None:
                return

        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            port = server.server_address[1]
            api = HttpControlPlane(
                CliConfig(api_url=f"http://127.0.0.1:{port}", credential=SECRET, mock=False)
            )
            with tempfile.TemporaryDirectory() as tmp:
                directory = Path(tmp)
                _repo(directory)
                stdout = io.StringIO()
                stderr = io.StringIO()
                code = main(
                    _live_args(directory),
                    stdout=stdout,
                    stderr=stderr,
                    env={"AERODECK_TOKEN": SECRET},
                    home=directory / "home",
                    api=api,
                )
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=2)
        self.assertEqual(seen, ["/api/v1/deployments/draft"])
        self.assertEqual(code, 1)
        self.assertNotIn(SECRET, stdout.getvalue() + stderr.getvalue())
        self.assertIn("***", stderr.getvalue())

    def test_a_deployment_id_with_a_newline_stays_in_the_path(self) -> None:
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
                CliConfig(api_url=f"http://127.0.0.1:{port}", credential=SECRET, mock=False)
            )
            with self.assertRaises(Exception):
                list(api.stream("bad\nid"))
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=2)
        self.assertEqual(seen, ["/api/v1/deployments/bad%0Aid/logs"])
        self.assertNotIn("\n", seen[0])


class BlueprintTest(unittest.TestCase):
    def test_launch_uses_the_blueprint_port_service_addon_and_plain_default(self) -> None:
        bodies: list[tuple[str, bytes]] = []

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self) -> None:  # noqa: N802
                length = int(self.headers.get("Content-Length", "0"))
                bodies.append((self.path, self.rfile.read(length)))
                if self.path == "/api/v1/deployments/draft":
                    raw = json.dumps({"deployment": {"id": "dep-1", "status": "draft"}}).encode()
                    self._json(201, raw)
                    return
                if self.path.endswith("/security/scan"):
                    self._json(200, b'{"outcome":"no_manifest"}')
                    return
                if self.path.endswith("/launch"):
                    self._json(202, b'{"id":"dep-1","status":"queued"}')
                    return
                self._json(404, b"{}")

            def do_GET(self) -> None:  # noqa: N802
                raw = b"data: Done\n\n"
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def _json(self, status: int, body: bytes) -> None:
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
                CliConfig(api_url=f"http://127.0.0.1:{port}", credential=SECRET, mock=False)
            )
            with tempfile.TemporaryDirectory() as tmp:
                directory = Path(tmp)
                (directory / "aerodeck.yaml").write_text(
                    "\n".join(
                        [
                            "version: 1",
                            "name: payments",
                            "build:",
                            "  strategy: compose",
                            "  service: web",
                            "  port: 3000",
                            "addons:",
                            "  - type: postgres",
                            "    version: \"16\"",
                            "env:",
                            "  - key: PUBLIC_NAME",
                            "    secret: false",
                            "    required: false",
                            "    default: portal",
                            "  - key: SESSION_SECRET_KEY",
                            "    secret: true",
                            "    required: false",
                            "    default: planted-secret",
                            "",
                        ]
                    ),
                    encoding="utf-8",
                )
                stdout = io.StringIO()
                stderr = io.StringIO()
                code = main(
                    _live_args(directory),
                    stdout=stdout,
                    stderr=stderr,
                    env={"AERODECK_TOKEN": SECRET},
                    home=directory / "home",
                    api=api,
                )
                self.assertEqual(code, 0, stderr.getvalue())
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=2)
        launch = json.loads(next(body for path, body in bodies if path.endswith("/launch")))
        plan = launch["plan"]
        self.assertEqual(plan["blueprint"]["build"]["port"], 3000)
        self.assertEqual(plan["blueprint"]["build"]["service"], "web")
        self.assertEqual(plan["blueprint"]["build"]["strategy"], "compose")
        self.assertEqual(plan["selected_addons"], ["postgres"])
        self.assertEqual(plan["variables"], [{"key": "PUBLIC_NAME", "value": "portal", "secret": False, "redacted": False}])
        self.assertNotIn(b"planted-secret", b"".join(body for _, body in bodies))

    def test_a_required_secret_stops_before_the_control_plane_is_called(self) -> None:
        server, thread, seen = _launch_server("")
        try:
            port = server.server_address[1]
            api = HttpControlPlane(
                CliConfig(api_url=f"http://127.0.0.1:{port}", credential=SECRET, mock=False)
            )
            with tempfile.TemporaryDirectory() as tmp:
                directory = Path(tmp)
                (directory / "aerodeck.yaml").write_text(
                    "env:\n  - key: GITLAB_TOKEN\n    secret: true\n    required: true\n    default: planted-secret\n",
                    encoding="utf-8",
                )
                stdout = io.StringIO()
                stderr = io.StringIO()
                code = main(
                    _live_args(directory),
                    stdout=stdout,
                    stderr=stderr,
                    env={"AERODECK_TOKEN": SECRET},
                    home=directory / "home",
                    api=api,
                )
                text = stdout.getvalue() + stderr.getvalue()
                self.assertEqual(code, 1)
                self.assertIn("GITLAB_TOKEN", stderr.getvalue())
                self.assertNotIn("planted-secret", text)
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=2)
        self.assertEqual(seen, [])

    def test_the_dependency_scan_waits_for_clone_and_advisories(self) -> None:
        recorded: list[tuple[str, float | None]] = []

        class Response:
            def __init__(self, status: int, body: bytes) -> None:
                self.status = status
                self._body = body

            def read(self) -> bytes:
                return self._body

            def __enter__(self) -> "Response":
                return self

            def __exit__(self, *args: object) -> bool:
                return False

        class Opener:
            def open(self, request: object, timeout: float | None = None) -> Response:
                url = str(getattr(request, "full_url", ""))
                recorded.append((url, timeout))
                if url.endswith("/draft"):
                    return Response(201, b'{"deployment":{"id":"dep-1","status":"draft"}}')
                if url.endswith("/security/scan"):
                    return Response(200, b'{"outcome":"no_manifest"}')
                if url.endswith("/launch"):
                    return Response(202, b'{"id":"dep-1","status":"queued"}')
                return Response(404, b"{}")

        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp)
            _repo(directory)
            api = HttpControlPlane(
                CliConfig(api_url="http://127.0.0.1:9", credential=SECRET, mock=False)
            )
            api._opener = Opener()  # type: ignore[assignment]
            stdout = io.StringIO()
            stderr = io.StringIO()
            code = main(
                _live_args(directory),
                stdout=stdout,
                stderr=stderr,
                env={"AERODECK_TOKEN": SECRET},
                home=directory / "home",
                api=api,
            )
            self.assertEqual(code, 1, stderr.getvalue())
        drafts = [timeout for url, timeout in recorded if url.endswith("/draft")]
        scans = [timeout for url, timeout in recorded if url.endswith("/security/scan")]
        self.assertEqual(drafts, [15.0])
        self.assertEqual(scans, [SCAN_TIMEOUT])
        self.assertGreaterEqual(SCAN_TIMEOUT, 75)


class BlueprintReaderTest(unittest.TestCase):
    def test_an_omitted_port_uses_the_dockerfile_expose(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp)
            (directory / "Dockerfile").write_text("FROM scratch\nEXPOSE 8080\n", encoding="utf-8")
            (directory / "aerodeck.yaml").write_text("build:\n  strategy: dockerfile\n", encoding="utf-8")
            spec = read_launch_spec(directory, REPO)
        build = spec.blueprint["build"]
        assert isinstance(build, dict)
        self.assertEqual(build["port"], 8080)

    def test_an_unreadable_compose_file_does_not_block_a_dockerfile(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp)
            (directory / "Dockerfile").write_text("FROM scratch\nEXPOSE 8080\n", encoding="utf-8")
            (directory / "docker-compose.yaml").write_text("services:\n  web:\n    command: |\n      echo hi\n", encoding="utf-8")
            spec = read_launch_spec(directory, REPO)
        build = spec.blueprint["build"]
        assert isinstance(build, dict)
        self.assertEqual(build["strategy"], "dockerfile")
        self.assertEqual(build["port"], 8080)
        self.assertNotIn("compose_file", build)
        self.assertEqual(spec.selected_addons, [])

    def test_a_hash_inside_a_value_is_kept(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp)
            (directory / "aerodeck.yaml").write_text(
                "env:\n  - key: PUBLIC_URL\n    secret: false\n    required: false\n"
                "    default: https://example.com/path#section\n",
                encoding="utf-8",
            )
            spec = read_launch_spec(directory, REPO)
        self.assertEqual(spec.variables[0]["value"], "https://example.com/path#section")

    def test_yaml_truthy_secrets_are_not_copied(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp)
            (directory / "aerodeck.yaml").write_text(
                "env:\n  - key: GITLAB_TOKEN\n    secret: yes\n    required: true\n    default: planted-secret\n",
                encoding="utf-8",
            )
            with self.assertRaises(CliError) as caught:
                read_launch_spec(directory, REPO)
        self.assertIn("GITLAB_TOKEN", caught.exception.message)
        self.assertNotIn("planted-secret", caught.exception.message)
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp)
            (directory / "aerodeck.yaml").write_text(
                'env:\n  - key: API_TOKEN\n    secret: "true"\n    required: false\n    default: planted-secret\n',
                encoding="utf-8",
            )
            spec = read_launch_spec(directory, REPO)
        self.assertEqual(spec.variables, [])

    def test_flow_style_blueprint_fields_are_read(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp)
            (directory / "aerodeck.yaml").write_text(
                "build: {strategy: compose, service: web, port: 3000}\naddons: []\nenv: []\n",
                encoding="utf-8",
            )
            spec = read_launch_spec(directory, REPO)
        build = spec.blueprint["build"]
        assert isinstance(build, dict)
        self.assertEqual(build["port"], 3000)
        self.assertEqual(build["strategy"], "compose")
        self.assertEqual(build["service"], "web")
        self.assertEqual(spec.selected_addons, [])
        self.assertEqual(spec.variables, [])

    def test_a_flow_map_in_a_block_list_is_read(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp)
            (directory / "aerodeck.yaml").write_text(
                "addons:\n  - {type: postgres}\n"
                "env:\n  - {key: PUBLIC_NAME, default: portal, secret: false, required: false}\n",
                encoding="utf-8",
            )
            spec = read_launch_spec(directory, REPO)
        self.assertEqual(spec.selected_addons, ["postgres"])
        self.assertEqual(spec.variables[0]["value"], "portal")

    def test_a_flow_value_may_contain_a_colon(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp)
            (directory / "aerodeck.yaml").write_text(
                "env: [{key: PUBLIC_URL, default: https://example.com/path, secret: false, required: false}]\n",
                encoding="utf-8",
            )
            spec = read_launch_spec(directory, REPO)
        self.assertEqual(spec.variables[0]["value"], "https://example.com/path")

    def test_a_quoted_or_spaced_secret_key_is_not_swallowed(self) -> None:
        samples = (
            'env: [{key: GITLAB_TOKEN, default: planted-secret "secret": true}]\n',
            "env: [{key: GITLAB_TOKEN, default: planted-secret secret : true}]\n",
        )
        for sample in samples:
            with tempfile.TemporaryDirectory() as tmp:
                directory = Path(tmp)
                (directory / "aerodeck.yaml").write_text(sample, encoding="utf-8")
                with self.assertRaises(CliError) as caught:
                    read_launch_spec(directory, REPO)
            self.assertNotIn("planted-secret", caught.exception.message)

    def test_a_colon_inside_a_flow_value_is_kept(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp)
            (directory / "aerodeck.yaml").write_text(
                "env: [{key: PUBLIC_URL, default: see note:https://example.com/path, secret: false, required: false}]\n",
                encoding="utf-8",
            )
            spec = read_launch_spec(directory, REPO)
        self.assertEqual(spec.variables[0]["value"], "see note:https://example.com/path")

    def test_a_missing_flow_comma_does_not_copy_a_secret(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp)
            (directory / "aerodeck.yaml").write_text(
                "env: [{key: GITLAB_TOKEN, default: planted-secret secret: true}]\n",
                encoding="utf-8",
            )
            with self.assertRaises(CliError) as caught:
                read_launch_spec(directory, REPO)
        self.assertNotIn("planted-secret", caught.exception.message)

    def test_an_invalid_expose_falls_back_to_port_8000(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp)
            (directory / "Dockerfile").write_text("FROM scratch\nEXPOSE 99999\n", encoding="utf-8")
            (directory / "aerodeck.yaml").write_text("build:\n  strategy: dockerfile\n", encoding="utf-8")
            spec = read_launch_spec(directory, REPO)
        build = spec.blueprint["build"]
        assert isinstance(build, dict)
        self.assertEqual(build["port"], 8000)


class ScriptTest(unittest.TestCase):
    def test_script_without_a_credential_names_login(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            completed = subprocess.run(
                [sys.executable, str(SCRIPT), "deploy", "--repo", REPO, "--directory", tmp],
                text=True,
                capture_output=True,
                env={"HOME": tmp, "PATH": os.environ.get("PATH", "")},
                check=False,
            )
        self.assertEqual(completed.returncode, 1)
        self.assertIn(LOGIN_HINT, completed.stderr)
        self.assertNotIn(SECRET, completed.stdout + completed.stderr)


if __name__ == "__main__":
    unittest.main()
