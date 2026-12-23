import argparse
import asyncio
import json
import logging
import os
import re
import sys
import webbrowser
from collections.abc import Callable, Sequence
from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

import httpx

from . import auth
from .credentials import load_default_server_url
from .errors import EXIT_SERVER, EXIT_USAGE, CliError
from .mcp_session import McpToolSession, open_mcp_session
from .output import render_error_json, render_login, render_spaces, render_tool_text

logger = logging.getLogger("codekb_cli")

SPACE_ARGUMENT = "space_id"
SPACES_PAGE_TOOL = "list_spaces"
IMPACT_TOOL = "impact_of_change"
# How the tool starts a readable report.
IMPACT_TEXT_HEADING = "Change impact."
# The server's tools answer their own failures as ordinary text; these are its access refusals.
ACCESS_REFUSAL = re.compile(
    r"You do not have |You don't have the correct permissions |Could not check your git permissions"
    r"|This hyperspace has no accessible member spaces\.|Your \S+ credentials have expired\."
)


@dataclass(frozen=True)
class Environment:
    """What a command touches outside the process; tests replace these."""

    transport: httpx.AsyncBaseTransport | None = None
    open_browser: Callable[[str], bool] = webbrowser.open
    now: Callable[[], datetime] = field(default=lambda: datetime.now(UTC))

    def open_session(
        self, server_url: str, token: str
    ) -> AbstractAsyncContextManager[McpToolSession]:
        return open_mcp_session(server_url, token, self.transport)


class _UsageParser(argparse.ArgumentParser):
    def error(self, message: str):
        raise CliError(EXIT_USAGE, message)


def _build_parser() -> argparse.ArgumentParser:
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument(
        "--url", help="CodeKB server URL (default: CODEKB_URL, else the last login)"
    )
    common.add_argument("--json", action="store_true", help="print one JSON document")
    common.add_argument("--verbose", action="store_true", help="print request lines to stderr")

    parser = _UsageParser(prog="codekb", description="Command-line client for CodeKB.")
    commands = parser.add_subparsers(dest="command", required=True, parser_class=_UsageParser)

    login = commands.add_parser("login", parents=[common], help="sign in through the browser")
    login.add_argument("--client-id-url", help="https URL of a Client ID Metadata Document")

    spaces = commands.add_parser("spaces", help="work with spaces")
    spaces_commands = spaces.add_subparsers(
        dest="spaces_command", required=True, parser_class=_UsageParser
    )
    spaces_commands.add_parser("list", parents=[common], help="list the spaces you can read")

    query = commands.add_parser("query", parents=[common], help="run any MCP tool by name")
    query.add_argument("tool", help="MCP tool name, for example get_stats")
    query.add_argument("--space", help="space id, passed as the tool's space_id argument")
    query.add_argument(
        "--arg",
        action="append",
        default=[],
        metavar="KEY=VALUE",
        help="tool argument; the value is read as JSON when it parses, else as a string",
    )

    impact = commands.add_parser(
        "impact", parents=[common], help="what a diff can affect; links are inferred, not proven"
    )
    impact.add_argument("--space", required=True, help="space the diff applies to")
    impact.add_argument("--diff", required=True, help="unified diff file, or - for standard input")
    impact.add_argument("--max-depth", type=int, help="levels of callers to walk (1-50)")
    return parser


def _parse_tool_arguments(assignments: Sequence[str]) -> dict[str, Any]:
    arguments: dict[str, Any] = {}
    for assignment in assignments:
        key, separator, raw_value = assignment.partition("=")
        if not separator or not key:
            raise CliError(EXIT_USAGE, f"--arg expects KEY=VALUE, got '{assignment}'")
        try:
            arguments[key] = json.loads(raw_value)
        except ValueError:
            arguments[key] = raw_value
    return arguments


def _resolve_server_url(explicit_url: str | None) -> str:
    url = explicit_url or os.environ.get("CODEKB_URL") or load_default_server_url()
    if not url:
        raise CliError(EXIT_USAGE, "No server URL: pass --url, set CODEKB_URL or run codekb login")
    return auth.validate_server_url(url)


def _build_tool_call(
    tool: str, schemas: dict[str, dict[str, Any]], space: str | None, arguments: dict[str, Any]
) -> dict[str, Any]:
    if tool not in schemas:
        raise CliError(
            EXIT_USAGE, f"Unknown tool '{tool}'. Available: {', '.join(sorted(schemas))}"
        )
    properties = schemas[tool].get("properties", {})
    if space is not None:
        if SPACE_ARGUMENT not in properties:
            raise CliError(
                EXIT_USAGE, f"{tool} takes no space argument; pass a space-qualified id instead"
            )
        if SPACE_ARGUMENT in arguments:
            raise CliError(EXIT_USAGE, "The space was given twice (--space and --arg)")
        arguments = {**arguments, SPACE_ARGUMENT: space}
    unknown = sorted(set(arguments) - set(properties))
    if unknown:
        raise CliError(EXIT_USAGE, f"{tool} has no argument {', '.join(unknown)}")
    missing = [name for name in schemas[tool].get("required", []) if name not in arguments]
    if missing:
        raise CliError(EXIT_USAGE, f"{tool} needs {', '.join(missing)} (--space or --arg)")
    return arguments


def _is_failure_text(tool: str, text: str, raw_output: bool) -> bool:
    if tool == IMPACT_TOOL:
        # Only a report counts, so a failure worded any other way is still one.
        return not text.startswith("{" if raw_output else IMPACT_TEXT_HEADING)
    return text.startswith(f"{tool} failed:") or ACCESS_REFUSAL.match(text) is not None


async def _call_tool(session: McpToolSession, tool: str, arguments: dict[str, Any]) -> str:
    result = await session.call_tool(tool, arguments)
    if result.is_error or _is_failure_text(tool, result.text, bool(arguments.get("raw_output"))):
        raise CliError(EXIT_SERVER, result.text or f"{tool} failed")
    return result.text


async def _list_all_spaces(session: McpToolSession) -> list[dict[str, Any]]:
    spaces: list[dict[str, Any]] = []
    offset = 0
    while True:
        text = await _call_tool(session, SPACES_PAGE_TOOL, {"offset": offset})
        try:
            page = json.loads(text)
            spaces.extend(page["items"])
            has_more, next_offset = page["has_more"], page["next_offset"]
        except (ValueError, KeyError, TypeError):
            raise CliError(EXIT_SERVER, text or "Unexpected answer from list_spaces")
        if not has_more:
            return spaces
        offset = next_offset


def _read_diff(source: str) -> str:
    try:
        if source == "-":
            diff = sys.stdin.read()
        else:
            with open(source, encoding="utf-8", errors="replace") as diff_file:
                diff = diff_file.read()
    except OSError as error:
        raise CliError(EXIT_USAGE, f"Cannot read the diff: {error.strerror}")
    if not diff.strip():
        raise CliError(EXIT_USAGE, "The diff is empty")
    return diff


async def _impact(session: McpToolSession, arguments: argparse.Namespace, diff: str) -> str:
    call: dict[str, Any] = {
        "targets": arguments.space,
        "diff": diff,
        "raw_output": arguments.json,
    }
    if arguments.max_depth is not None:
        call["max_depth"] = arguments.max_depth
    return render_tool_text(await _call_tool(session, IMPACT_TOOL, call), arguments.json)


async def _run_command(arguments: argparse.Namespace, environment: Environment) -> str | None:
    server_url = _resolve_server_url(arguments.url)
    if arguments.command == "login":
        await auth.login(
            server_url,
            client_id_url=arguments.client_id_url,
            open_browser=environment.open_browser,
            announce=lambda message: print(message, file=sys.stderr),
            transport=environment.transport,
            now=environment.now,
        )
        return render_login(server_url, arguments.json)
    # Read before connecting, so a wrong path is a usage error and nothing is sent.
    diff = _read_diff(arguments.diff) if arguments.command == "impact" else ""
    token = await auth.access_token_for(
        server_url, transport=environment.transport, now=environment.now
    )
    async with environment.open_session(server_url, token) as session:
        if arguments.command == "spaces":
            return render_spaces(await _list_all_spaces(session), arguments.json)
        if arguments.command == "impact":
            return await _impact(session, arguments, diff)
        tool_arguments = _parse_tool_arguments(arguments.arg)
        schemas = await session.tool_input_schemas()
        call = _build_tool_call(arguments.tool, schemas, arguments.space, tool_arguments)
        return render_tool_text(await _call_tool(session, arguments.tool, call), arguments.json)


def _report_error(error: CliError, as_json: bool) -> None:
    print(error.message, file=sys.stderr)
    if as_json:
        print(render_error_json(error.code, error.message))


def main(argv: Sequence[str] | None = None, environment: Environment | None = None) -> int:
    argv = sys.argv[1:] if argv is None else list(argv)
    as_json = "--json" in argv
    try:
        arguments = _build_parser().parse_args(argv)
        as_json = arguments.json
        if arguments.verbose:
            logging.basicConfig(level=logging.INFO, stream=sys.stderr, format="%(message)s")
        output = asyncio.run(_run_command(arguments, environment or Environment()))
    except CliError as error:
        _report_error(error, as_json)
        return error.code
    except Exception as error:
        logger.debug("unexpected failure", exc_info=True)
        failure = CliError(EXIT_SERVER, f"Unexpected failure: {type(error).__name__}")
        _report_error(failure, as_json)
        return failure.code
    if output:
        print(output)
    return 0
