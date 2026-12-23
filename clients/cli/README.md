# codekb command-line client

A small client for a CodeKB server. It signs in through the server's OAuth endpoints (authorization code with PKCE and a loopback redirect) and runs the server's MCP tools from a terminal or CI. It is a separate Python project: it does not import `backend/src`, and the container image does not include it.

## Install and run

```bash
cd clients/cli
uv sync
uv run codekb login --url https://<your-codekb-host>
uv run codekb spaces list
uv run codekb query get_stats --space <space-id> --json
git diff origin/main... | uv run codekb impact --space <space-id> --diff -
```

The links in an impact report are inferred from names, not proven; the report lists what it did not examine. Exit code 0 means that the report was produced, not that the change is safe.

To get a `codekb` command on the path: `uv tool install ./clients/cli`.

## CI

Set `CODEKB_URL` and `CODEKB_TOKEN` (an access token). No login and no cache file are used.

```bash
CODEKB_URL=https://<host> CODEKB_TOKEN=<token> codekb query get_stats --space <space-id> --json
```

## Client ID Metadata Document

`codekb login --client-id-url https://<host>/client.json` signs in with a Client ID Metadata Document as the client id, when the server advertises support for it (`CODEKB_OAUTH_CIMD_ENABLED`). Without it the client registers through dynamic client registration.

## Settings

| Variable | Meaning | Default |
| --- | --- | --- |
| `CODEKB_URL` | Server URL; `--url` overrides it | the last login |
| `CODEKB_TOKEN` | Access token for CI; used as is | none |
| `CODEKB_CONFIG_DIR` | Folder of the token cache (`credentials.json`, mode 0600) | `~/.config/codekb` |

## Exit codes

0 success, 1 usage error, 2 authentication error, 3 server or network error. With `--json`, stdout always holds one valid JSON document, an error as `{"error": {"code": ..., "message": ...}}`.

## Skill

`skill/SKILL.md` describes the commands to an AI coding assistant. Copy it into the assistant's skills folder.

## Tests

```bash
cd clients/cli
uv run pytest
```

The tests use no network: a mock HTTP transport, a fake MCP session and an in-process MCP server.
