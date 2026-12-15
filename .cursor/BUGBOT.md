# Review rules for Bugbot

Review pull requests in this repository. These tools are Python 3.12 scripts and use only the standard library. Report each finding with a severity (BLOCKER, MAJOR, MINOR, NIT) and cite the file and line.

Severity:

- **BLOCKER** — must be fixed before merge (a leaked credential, a token sent when it should stay local, a broken command contract).
- **MAJOR** — should be fixed before merge unless the author justifies it in the pull request.
- **MINOR** — maintainability. Fix now or in a follow-up.
- **NIT** — optional polish.

How to review:

- Use your normal review format.
- Read the whole function or file before reporting. Do not report a missing check that exists outside the changed lines.
- Report only what you can point to in the code.

## What this repository is

- `packages/cli` is `aerodeck login` and `aerodeck deploy`.
- `packages/mcp-server` is started with `python scripts/aerodeck_mcp.py mcp`.
- `packages/api-client` is the HTTP client both packages import.
- `AERODECK_TOKEN` and `AERODECK_API_TOKEN` are the API token. Either name works.
- An unset `AERODECK_API_URL` stays on the local mock and does not send the token.
- A live CLI deploy passes both `--project-id` and `--environment-id`.
- Rollback does nothing until `confirm` is the boolean `true`.
- `aerodeck deploy` with no saved token and no `AERODECK_TOKEN` or `AERODECK_API_TOKEN` prints `Run aerodeck login.`
- The MCP process with no token writes `Missing AeroDeck API token`.
- Neither command prints the token. `aerodeck login` writes `Token saved. It will not be printed.`

## Security (BLOCKER)

- A committed token, API key, private key, connection string, or `.env` value.
- Printing, logging, or returning `AERODECK_TOKEN`, `AERODECK_API_TOKEN`, or the saved credential.
- Sending the bearer token when `AERODECK_API_URL` is unset, or following a redirect or a proxy with that token.
- Copying a blueprint value marked secret into the launch plan or into command output.
- `eval`, `exec`, `pickle` on untrusted input, `shell=True`, or a shell command built from a string.

## Other checks

- A new third-party runtime dependency → MAJOR. These scripts stay on the standard library.
- A behaviour change without a test → MAJOR.
- A swallowed exception (`except Exception: pass`) → MAJOR.
- A GitHub Action that is not pinned to a commit SHA, or a workflow with `permissions` broader than the job needs → MAJOR.
- Removing the Trivy secret and vulnerability scan, or letting a high or critical finding pass → MAJOR. The scan uses `contents: read`.
- Duplicated logic of about five identical lines, or the same validation in two places → MAJOR. The shared client belongs in `packages/api-client`.
- A function past about 50 lines, or a public function missing type hints → MINOR.
- Commented-out code, debug prints, or a leftover `breakpoint()` → MINOR.

## Releases

A release is a GitHub release of this source tree. GitHub attaches the source zip and tar.gz. The workflow uploads nothing else.

- An npm publish, a binary, or an extra release asset → BLOCKER.
- A release job that runs on a pull request, or that uses a token other than the default `GITHUB_TOKEN` → BLOCKER.
- The release job runs on a push to `main`, after the unit tests pass. `contents: write` on that job is required to push the tag.
- Commits that should cut a release use conventional messages. `feat:` bumps the minor version. `fix:` bumps the patch version. A commit without `feat:` or `fix:` does not cut a release.
- The first tag is `v0.1.0`, the same version the MCP server reports. A first automatic version of `1.0.0` → BLOCKER.
- After `v0.1.0` exists, conventional commits on `main` cut the next release.
- semantic-release in the release workflow is a CI tool. It is not a runtime dependency of the Python scripts.
