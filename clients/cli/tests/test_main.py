import json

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
