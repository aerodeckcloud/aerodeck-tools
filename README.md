# AeroDeck tools

Public source for the AeroDeck CLI and the Cursor MCP server. Both are Python 3.12 scripts and use only the Python standard library.

Download a release source archive, or clone this repository. A release contains this source tree.

The tree has three packages:

- `packages/cli` provides `aerodeck login` and `aerodeck deploy`.
- `packages/mcp-server` provides the MCP process.
- `packages/api-client` is the HTTP client those two packages import.

`AERODECK_TOKEN` and `AERODECK_API_TOKEN` are the API token. Either name works. `AERODECK_API_URL` is the control-plane base URL. An unset API URL stays on the local mock and does not send the token. Do not commit a token.

## CLI

Requires Python 3.12.

```bash
python packages/cli/scripts/aerodeck login
python packages/cli/scripts/aerodeck deploy
```

`aerodeck login` asks for a token from Profile and Security and writes it to `~/.config/aerodeck/credentials`. The token is not printed. A deploy with no saved token and no `AERODECK_TOKEN` or `AERODECK_API_TOKEN` prints `Run aerodeck login.`

`aerodeck deploy` inspects the current directory. Pass `--repo https://github.com/OWNER/REPO` when that directory has no GitHub origin. With `AERODECK_API_URL` unset, the command stays on the local mock. A mock run that finishes prints `LIVE`.

To call a control plane, set `AERODECK_API_URL` to an `http://` or `https://` URL and pass both `--project-id` and `--environment-id`. A finished provision prints `LIVE`. A failed provision prints `Deployment failed`.

## MCP server

From `packages/mcp-server`, start the process with:

```bash
python scripts/aerodeck_mcp.py mcp
```

Set `AERODECK_TOKEN` or `AERODECK_API_TOKEN` before starting it. If neither is set, the process writes `Missing AeroDeck API token` and exits. It does not print a token. With `AERODECK_API_URL` unset, the process stays on the local mock and does not send the token.

Cursor starts it as a local command. Use a placeholder for the token:

```json
{
  "mcpServers": {
    "aerodeck": {
      "command": "python",
      "args": ["/absolute/path/packages/mcp-server/scripts/aerodeck_mcp.py", "mcp"],
      "env": {
        "AERODECK_TOKEN": "<token>"
      }
    }
  }
}
```

Leave `AERODECK_API_URL` out of `env` to stay on the mock. Set it to an `http://` or `https://` URL to call a control plane. A live deploy needs both `project_id` and `environment_id`. It creates a draft, scans dependencies, and launches. The launch plan uses port 8000 and strategy `auto`, because the process does not read the repository files. Use `aerodeck deploy` in the repository when the blueprint sets a port or addons. The process also exposes status, logs, and rollback. Rollback waits until `confirm` is the boolean `true`.

The source archive is the GitHub release for this repository. The first release is `v0.1.0`. Later `feat:` commits on `main` bump the minor version, and `fix:` commits bump the patch version.

## Tests

```bash
python packages/cli/tests/test_cli.py
python packages/mcp-server/tests/test_tools.py
```
