---
name: codekb
description: Query a CodeKB server from the terminal. Use it to list analyzed code spaces and to find components, trace calls and dependencies, or read source, before changing an existing codebase.
---

# codekb command-line client

`codekb` talks to a CodeKB server over its MCP endpoint, so every query is one of the server's MCP tools. It reads only; it never changes a space.

## Setup

- A person signs in once with `codekb login --url https://<host>`. A browser opens; the tokens are cached under `~/.config/codekb` (`CODEKB_CONFIG_DIR` overrides the folder).
- In CI or any non-interactive run, set `CODEKB_TOKEN` to an access token and `CODEKB_URL` to the server URL. The token is used as is; nothing is written to disk.
- `--url` overrides `CODEKB_URL`, which overrides the URL of the last login. The URL must be https (http only for localhost).

## Commands

Add `--json` to any command to get one valid JSON document on stdout.

| Command | Use it to |
| --- | --- |
| `codekb spaces list` | List the spaces you may read: `<space_id>  <space_name>  <status>`. JSON: `{"total": n, "items": [{"space_id", "space_name", "status"}]}` |
| `codekb query <tool> [--space <id>] [--arg key=value ...]` | Run an MCP tool by name |
| `codekb impact --space <id> --diff <file or -> [--max-depth n]` | What a unified diff can affect: direct and indirect callers, how each is reached and the entry points they belong to |

`--space <id>` is passed as the tool's `space_id` argument. A value in `--arg key=value` is read as JSON when it parses (`depth=3` is the number 3), otherwise as a string. Tools that take a component need a space-qualified id, `space_id::component_name`, passed with `--arg`.

Tools for `codekb query`:

| Tool | Arguments | When |
| --- | --- | --- |
| `get_component_from_description` | `query`, optional `space_id`, `n_results` | Start here: find components by meaning |
| `find_component` | `name` | The exact component name is known |
| `search_components` | `pattern` | Wildcard name search |
| `list_components` | `space_id`, optional `component_type` | Browse a space |
| `show_component` | `name` | Read a component's source |
| `show_dependencies` | `component`, `raw_output=true` | Callers and callees; `raw_output=true` includes incoming dependents for impact analysis |
| `trace_flow` | `component`, optional `depth` | Calls made from a function |
| `get_call_graph_with_source` | `component_id`, optional `depth` | Call graph with source |
| `get_stats`, `get_space_details`, `load_knowledge_base` | `space_id` | State of a space |
| `list_hyperspaces`, `get_hyperspace_details` | `hyperspace_id` for details | Groups of related spaces |

Example:

```
codekb query get_component_from_description --arg query="retry failed uploads" --space my-space --json
codekb query show_dependencies --arg component=my-space::Uploader.retry --arg raw_output=true
```

With `--json`, a tool that answers in plain text is wrapped as `{"text": "..."}`.

## Reading an impact report

```
git diff origin/main... | codekb impact --space my-space --diff - --json
```

Every link is inferred from names in the source and none is proven. Before saying that something is unaffected, read `not_examined` (files and lines that matched nothing, unresolved references, parse errors, the depth limit) and `limitations`. An entry with `name_ambiguous: true` rests on a name that more than one component has. An empty `affected` list is not proof. The exit code is 0 whatever the report lists; it does not judge the change.

## Exit codes

| Code | Meaning |
| --- | --- |
| 0 | Success |
| 1 | Usage error: bad arguments, unknown tool, missing argument, URL not https |
| 2 | Authentication error: not signed in, token refused or expired. Run `codekb login` |
| 3 | Server or network error: 5xx, timeout, connection failure, a tool that reports an error |

Errors go to stderr. With `--json`, stdout also holds `{"error": {"code": <exit code>, "message": "..."}}`, so stdout is always valid JSON.
