import io
import json

import pytest

from codekb_cli.main import main
from codekb_cli.mcp_session import ToolResult

from .conftest import SCHEMAS, FakeEnvironment, FakeToolSession, ok

SPACES_PAGE = {
    "total": 2,
    "offset": 0,
    "limit": 100,
    "returned": 2,
    "has_more": False,
    "next_offset": None,
    "items": [
        {"space_id": "alpha", "space_name": "Alpha", "status": "READY"},
        {"space_id": "beta", "space_name": "Beta", "status": "ANALYZING"},
    ],
}


def run(argv, session, capsys):
    environment = FakeEnvironment(session)
    code = main(argv, environment)
    captured = capsys.readouterr()
    return code, captured.out, captured.err, environment


def test_spaces_list_prints_readable_spaces(signed_in, capsys):
    session = FakeToolSession(SCHEMAS, {"list_spaces": [ok(json.dumps(SPACES_PAGE))]})
    code, out, _, _ = run(["spaces", "list"], session, capsys)
    assert code == 0
    assert out.splitlines() == ["alpha  Alpha  READY", "beta  Beta  ANALYZING"]


def test_spaces_list_json_merges_every_page(signed_in, capsys):
    first = {**SPACES_PAGE, "has_more": True, "next_offset": 1, "items": SPACES_PAGE["items"][:1]}
    second = {**SPACES_PAGE, "offset": 1, "items": SPACES_PAGE["items"][1:]}
    session = FakeToolSession(
        SCHEMAS, {"list_spaces": [ok(json.dumps(first)), ok(json.dumps(second))]}
    )
    code, out, _, _ = run(["spaces", "list", "--json"], session, capsys)
    assert code == 0
    assert json.loads(out)["items"] == SPACES_PAGE["items"]
    assert [arguments for _, arguments in session.calls] == [{"offset": 0}, {"offset": 1}]


def test_query_json_is_valid_json(signed_in, capsys):
    session = FakeToolSession(SCHEMAS, {"get_stats": [ok('{"files": 3}')]})
    code, out, _, _ = run(["query", "get_stats", "--space", "alpha", "--json"], session, capsys)
    assert code == 0
    assert json.loads(out) == {"files": 3}
    assert session.calls == [("get_stats", {"space_id": "alpha"})]


def test_query_json_wraps_plain_text_tool_output(signed_in, capsys):
    session = FakeToolSession(SCHEMAS, {"get_stats": [ok("3 files\nsecond line")]})
    code, out, _, _ = run(["query", "get_stats", "--space", "alpha", "--json"], session, capsys)
    assert code == 0
    assert json.loads(out) == {"text": "3 files\nsecond line"}


def test_query_text_prints_tool_output_as_returned(signed_in, capsys):
    session = FakeToolSession(SCHEMAS, {"get_stats": [ok("3 files")]})
    code, out, _, _ = run(["query", "get_stats", "--space", "alpha"], session, capsys)
    assert (code, out) == (0, "3 files\n")


def test_query_error_exits_3_with_json_error(signed_in, capsys):
    failing = ToolResult(text="get_stats failed: boom", is_error=True)
    session = FakeToolSession(SCHEMAS, {"get_stats": [failing]})
    code, out, err, _ = run(["query", "get_stats", "--space", "alpha", "--json"], session, capsys)
    assert code == 3
    assert json.loads(out) == {"error": {"code": 3, "message": "get_stats failed: boom"}}
    assert err.strip() == "get_stats failed: boom"


@pytest.mark.parametrize(
    ("tool", "answer"),
    [
        ("get_stats", "get_stats failed: no such space"),
        ("get_stats", "You do not have access to this space."),
        ("get_stats", "You don't have the correct permissions to access this hyperspace."),
        ("get_stats", "Your github credentials have expired. Reconnect your github token."),
        ("impact_of_change", "You do not have access to this space."),
        ("impact_of_change", "impact_of_change failed: the diff is larger than 2 MB."),
    ],
)
def test_query_exits_3_when_the_tool_answers_its_failure_as_text(signed_in, capsys, tool, answer):
    schemas = {tool: {"properties": {}}}
    session = FakeToolSession(schemas, {tool: [ok(answer)]})

    code, out, err, _ = run(["query", tool, "--json"], session, capsys)

    assert code == 3
    assert answer in err
    assert json.loads(out) == {"error": {"code": 3, "message": answer}}


def test_query_of_a_report_that_came_back_exits_0(signed_in, capsys):
    session = FakeToolSession(
        {"impact_of_change": {"properties": {}}},
        {"impact_of_change": [ok("Change impact. Inferred, not proven:")]},
    )

    code, _, _, _ = run(["query", "impact_of_change"], session, capsys)

    assert code == 0


def test_query_arg_values_are_json_when_they_parse(signed_in, capsys):
    session = FakeToolSession(SCHEMAS, {"trace_flow": [ok("{}")]})
    run(["query", "trace_flow", "--arg", "component=a::b", "--arg", "depth=3"], session, capsys)
    assert session.calls == [("trace_flow", {"component": "a::b", "depth": 3})]


def test_unknown_tool_exits_1(signed_in, capsys):
    session = FakeToolSession(SCHEMAS, {})
    code, out, err, _ = run(["query", "nope", "--json"], session, capsys)
    assert code == 1
    assert json.loads(out)["error"]["code"] == 1
    assert "Unknown tool 'nope'" in err
    assert session.calls == []


def test_bad_arg_exits_1(signed_in, capsys):
    session = FakeToolSession(SCHEMAS, {})
    code, _, err, _ = run(["query", "get_stats", "--arg", "novalue"], session, capsys)
    assert code == 1
    assert "KEY=VALUE" in err


def test_missing_required_argument_exits_1(signed_in, capsys):
    session = FakeToolSession(SCHEMAS, {})
    code, _, err, _ = run(["query", "get_stats"], session, capsys)
    assert code == 1
    assert "space_id" in err


def test_space_on_a_tool_without_space_argument_exits_1(signed_in, capsys):
    session = FakeToolSession(SCHEMAS, {})
    code, _, err, _ = run(["query", "find_component", "--space", "alpha"], session, capsys)
    assert code == 1
    assert "space-qualified" in err


def test_usage_error_exits_1_and_keeps_stdout_valid_json(capsys):
    code = main(["query", "--json"])
    captured = capsys.readouterr()
    assert code == 1
    assert json.loads(captured.out)["error"]["code"] == 1


def test_missing_token_exits_2(monkeypatch, capsys):
    monkeypatch.setenv("CODEKB_URL", "https://codekb.example.com")
    code, out, err, _ = run(["spaces", "list", "--json"], FakeToolSession({}, {}), capsys)
    assert code == 2
    assert json.loads(out)["error"]["code"] == 2
    assert "codekb login" in err


def test_ci_token_from_env_used_without_cache(signed_in, tmp_path, capsys):
    session = FakeToolSession(SCHEMAS, {"list_spaces": [ok(json.dumps(SPACES_PAGE))]})
    code, _, _, environment = run(["spaces", "list"], session, capsys)
    assert code == 0
    assert environment.tokens_seen == ["ci-token"]
    assert not (tmp_path / "config").exists()


def test_plain_http_server_url_is_refused(monkeypatch, capsys):
    code, _, err, _ = run(
        ["spaces", "list", "--url", "http://codekb.example.com"], FakeToolSession({}, {}), capsys
    )
    assert code == 1
    assert err.strip() == "Use an https URL"


def test_missing_server_url_exits_1(capsys):
    code, _, err, _ = run(["spaces", "list"], FakeToolSession({}, {}), capsys)
    assert code == 1
    assert "No server URL" in err


def test_unexpected_failure_exits_3_with_valid_json(signed_in, capsys):
    session = FakeToolSession(SCHEMAS, {"list_spaces": [ok("not json at all")]})
    code, out, _, _ = run(["spaces", "list", "--json"], session, capsys)
    assert code == 3
    assert json.loads(out)["error"]["code"] == 3


REPORT = '{"link_basis": "inferred_from_source_names", "affected": []}'
DIFF = "--- a/x.py\n+++ b/x.py\n@@ -1 +1 @@\n-a\n+b\n"


def _impact_session(answer: str) -> FakeToolSession:
    return FakeToolSession(SCHEMAS, {"impact_of_change": [ok(answer)]})


def test_impact_sends_the_diff_and_prints_the_report_as_json(signed_in, tmp_path, capsys):
    diff_file = tmp_path / "change.diff"
    diff_file.write_text(DIFF)
    session = _impact_session(REPORT)

    code, out, _, _ = run(
        ["impact", "--space", "alpha", "--diff", str(diff_file), "--max-depth", "3", "--json"],
        session,
        capsys,
    )

    assert code == 0
    assert json.loads(out)["link_basis"] == "inferred_from_source_names"
    assert session.calls == [
        ("impact_of_change", {"targets": "alpha", "diff": DIFF, "max_depth": 3, "raw_output": True})
    ]


def test_impact_reads_the_diff_from_standard_input(signed_in, monkeypatch, capsys):
    monkeypatch.setattr("sys.stdin", io.StringIO(DIFF))
    session = _impact_session("Change impact. Inferred, not proven:")

    code, out, _, _ = run(["impact", "--space", "alpha", "--diff", "-"], session, capsys)

    assert (code, out) == (0, "Change impact. Inferred, not proven:\n")
    assert session.calls[0][1]["diff"] == DIFF


@pytest.mark.parametrize("flags", [[], ["--json"]], ids=["text", "json"])
def test_impact_that_the_server_could_not_compute_exits_3(signed_in, monkeypatch, capsys, flags):
    monkeypatch.setattr("sys.stdin", io.StringIO(DIFF))
    session = _impact_session("impact_of_change failed: no such space")

    code, out, err, _ = run(
        ["impact", "--space", "alpha", "--diff", "-", *flags], session, capsys
    )

    assert code == 3
    assert "no such space" in err


@pytest.mark.parametrize("diff", ["", "missing.diff"], ids=["empty", "no_such_file"])
def test_impact_without_a_diff_is_a_usage_error(signed_in, monkeypatch, capsys, diff):
    monkeypatch.setattr("sys.stdin", io.StringIO(""))
    session = _impact_session(REPORT)

    code, _, _, _ = run(["impact", "--space", "alpha", "--diff", diff or "-"], session, capsys)

    assert (code, session.calls) == (1, [])
