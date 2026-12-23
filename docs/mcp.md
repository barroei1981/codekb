# MCP

CodeKB exposes its analysis to IDEs and AI assistants over the
[Model Context Protocol](https://modelcontextprotocol.io), using the Streamable
HTTP transport. The endpoint is `/mcp/mcp`: the MCP app is mounted at `/mcp`, and
its endpoint inside that mount is also `/mcp`.

## Connect a client

Add CodeKB to your client's MCP configuration. For Kiro, that is
`.kiro/settings/mcp.json` in a workspace or `~/.kiro/settings/mcp.json` for all
workspaces:

```json
{
  "mcpServers": {
    "aws-codekb": {
      "url": "https://<your-codekb-host>/mcp/mcp"
    }
  }
}
```

For a [local setup](local.md), use `http://localhost:8000/mcp/mcp`. Other
clients use the same URL; see their documentation for where the configuration
lives. Restart or reload the client after saving.

## Sign-in

On a deployment with sign-in on, such as the [CDK deployment](deployment.md),
an unauthenticated request gets a 401
that points the client to CodeKB's OAuth metadata. A client that supports MCP
authorization then opens your browser, you sign in with the same account as the
Web UI, and the client stores the token. CodeKB only accepts sign-in callbacks
to `localhost`, which is what desktop MCP clients use.

A client that doesn't support MCP authorization can't connect to a deployment
with sign-in on.

What you can see over MCP follows [space authorization](security.md#space-authorization),
the same as in the Web UI.

## Command-line client

[`clients/cli`](../clients/cli/README.md) holds `codekb`, a command-line client that signs in
with the same OAuth flow, runs these tools from a terminal or CI, and prints text or JSON. It is
not part of the container image. A packaged skill file describes its commands to an AI coding
assistant.

## Tools

| Tool | What it does |
| --- | --- |
| `get_component_from_description` | Finds components that match a plain-language description. The best starting point |
| `find_component` | Finds a component by its exact name |
| `search_components` | Finds components by wildcard name pattern |
| `list_components` | Lists components, optionally by type |
| `show_component` | Shows a component's source code and metadata |
| `show_dependencies` | Shows outgoing dependencies. Set `raw_output=true` to include incoming dependents for impact analysis. For JCL and COBOL it also lists the member references (programs, procedures, includes, copybooks), unresolved and ambiguous ones first |
| `trace_flow` | Traces the calls made from a function |
| `get_call_graph_with_source` | Returns a call graph with the source of every function in it |
| `impact_of_change` | Lists the direct and indirect callers of components, files or a unified diff, with how each is reached and the entry points they belong to. Every link is inferred from names, none is proven; the answer lists what was not examined |
| `related_documents` | Lists the design documents, ADRs and API operations linked to a component by a name or a route in their text, or the code a document is about. The links are matches, not verified facts |
| `get_stats` | Summarizes an analyzed codebase |
| `load_knowledge_base` | Checks a saved knowledge base and reports its summary |
| `list_spaces`, `get_space_details` | Lists spaces, or describes one |
| `list_hyperspaces`, `get_hyperspace_details` | Lists hyperspaces, or describes one with its spaces |

## First query

1. Call `list_spaces` to choose a space.
2. Start with `get_component_from_description` and describe the behavior you want
   to find.
3. Pass the returned space-qualified component ID to `show_component`.
4. For change impact, call `impact_of_change` with the component IDs, or with the
   space ID and the diff.

## Reading an impact report

`impact_of_change` and `POST /api/spaces/{id}/impact` (also
`POST /api/hyperspaces/{id}/impact`) work from the call graph, which is inferred from
names in the source:

- A link is never proven. One marked `name_ambiguous` rests on a name that another
  component also has, and may belong to that one.
- Reflection, dynamic dispatch, events, configuration, network calls and calls between
  spaces are not followed. An empty list does not mean that nothing is affected.
- `not_examined` names the files and changed lines that matched nothing, member spaces
  that could not be loaded, unresolved references, parse errors and whether the depth
  limit cut the walk. `omitted_spaces` counts the members you cannot read.
- `GET /api/spaces/{id}/components/{name}/documents` returns the same links as
  `related_documents`. An operation links to a handler only when method and route are equal;
  a route prefix given where a router is mounted is not seen, so such an operation has no link.
- A diff is matched on its old and new line numbers, since the indexed revision is not
  recorded. `matched_by` says which one found a target.
