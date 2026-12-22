"""GET /api/spaces/{id}/export (FR-32, LLD-61): JSON and Markdown files of a readable space."""

import asyncio
import json
import re
from unittest.mock import patch

import pytest

from src.authz.errors import ReadDenied
from src.service.space_export import SpaceExport
from test import refresh_characterization_support as support
from test.refresh_characterization_support import (
    BUCKET,
    TREE_V1,
    create_space_at,
    read_space_object,
    read_status,
    write_status,
)
from test.space_routes_support import client, signed_in_with_authorization

isolated_vector_store = pytest.fixture(autouse=True)(support.isolate_vector_store)
source_cache_cleanup = pytest.fixture(autouse=True)(
    support.discard_source_cache_entries_created_by_the_test
)
describing_bedrock = pytest.fixture(autouse=True)(support.describe_components_with_fake_bedrock)
service = pytest.fixture(support.get_service)
git_remote = pytest.fixture(support.serve_git_url_from_local_repository)

BUSINESS_OVERVIEW = "# Business\n\nCheckout charges a discounted price.\n"
TECHNOLOGY_STACK = "Python and TypeScript.\n"


def put_overview_document(service, space_id, filename, markdown):
    service.kb_manager.s3_client.put_object(
        Bucket=BUCKET,
        Key=f"spaces/{space_id}/docs/{filename}",
        Body=markdown.encode("utf-8"),
    )


@pytest.fixture
def exportable_space(service, git_remote):
    git_remote.commit(TREE_V1, "first version")
    space_id = create_space_at(service)
    put_overview_document(service, space_id, "business_overview.md", BUSINESS_OVERVIEW)
    put_overview_document(service, space_id, "technology_stack.md", TECHNOLOGY_STACK)
    return space_id


def export(space_id, export_format, *, authorization_on=True):
    with signed_in_with_authorization(authorization_on=authorization_on):
        return client().get(f"/api/spaces/{space_id}/export", params={"format": export_format})


def test_json_export_has_schema_components_and_overview(service, exportable_space):
    space_id = exportable_space

    response = export(space_id, "json")

    assert response.status_code == 200
    assert response.headers["content-type"] == "application/json"
    assert response.headers["content-disposition"] == (
        f'attachment; filename="{space_id}.codekb.json"'
    )
    document = response.json()
    stored = json.loads(read_space_object(service, space_id, "knowledge_base.json"))
    assert document["schema_version"] == "codekb.export.v1"
    assert document["exported_at"]
    assert document["space"]["space_id"] == space_id
    assert document["space"]["component_count"] == len(stored["components"])
    assert document["overview"] == {
        "business_overview": BUSINESS_OVERVIEW,
        "application_architecture": None,
        "technology_stack": TECHNOLOGY_STACK,
        "deployment_architecture": None,
    }
    exported = {component["id"]: component for component in document["components"]}
    assert set(exported) == {component["id"] for component in stored["components"]}
    described = [component for component in exported.values() if component.get("description")]
    assert described
    for component in stored["components"]:
        without_description = {
            key: value for key, value in exported[component["id"]].items() if key != "description"
        }
        assert without_description == component


def test_markdown_export_groups_components_by_file(service, exportable_space):
    space_id = exportable_space

    response = export(space_id, "md")

    assert response.status_code == 200
    assert response.headers["content-type"] == "text/markdown; charset=utf-8"
    assert response.headers["content-disposition"] == (
        f'attachment; filename="{space_id}.codekb.md"'
    )
    text = response.text
    assert text.startswith(f"# {space_id}\n")
    headings = re.findall(r"^#{2,3} .*$", text, flags=re.MULTILINE)
    assert headings == [
        "## Business Overview",
        "## Technology Stack",
        "## Components",
        "### core/checkout.py",
        "### core/legacy.py",
        "### core/pricing.py",
        "### web/cart.ts",
    ]
    assert "Checkout charges a discounted price." in text
    pricing_section = text.split("### core/pricing.py\n\n")[1].split("\n\n")[0]
    [line] = pricing_section.splitlines()
    assert re.fullmatch(r"- function `[^`]*apply_discount[^`]*` \(lines 1-3\): .+", line)


def test_export_refused_without_read(service, exportable_space):
    with (
        signed_in_with_authorization(authorization_on=True),
        patch("src.authz.repo_access.can_read", side_effect=ReadDenied()),
    ):
        response = client().get(f"/api/spaces/{exportable_space}/export", params={"format": "json"})

    assert response.status_code == 401
    assert response.json()["error"] == "read_denied"
    assert "overview" not in response.text


def test_export_of_a_deleted_space_is_refused(service, exportable_space):
    asyncio.run(service.delete_space(exportable_space))

    assert export(exportable_space, "json").status_code == 401


def test_git_url_redacted(service, exportable_space):
    space_id = exportable_space
    status = read_status(service, space_id)
    write_status(
        service,
        space_id,
        {**status, "git_url": "https://someone:s3cr3t-token@git.example.test/org/repo.git"},
    )

    for export_format in ("json", "md"):
        response = export(space_id, export_format)
        assert response.status_code == 200
        assert "s3cr3t-token" not in response.text
        assert "someone" not in response.text
    assert (
        export(space_id, "json").json()["space"]["git_url"]
        == "https://git.example.test/org/repo.git"
    )


@pytest.mark.parametrize("busy_status", ["REFRESHING", "ANALYZING", "FAILED"])
def test_export_not_ready_409(service, exportable_space, busy_status):
    status = read_status(service, exportable_space)
    write_status(service, exportable_space, {**status, "status": busy_status})

    response = export(exportable_space, "json")

    assert response.status_code == 409
    assert response.json() == {"detail": "The space is not ready to export."}


def test_refresh_failed_space_can_still_be_exported(service, exportable_space):
    status = read_status(service, exportable_space)
    write_status(service, exportable_space, {**status, "status": "REFRESH_FAILED"})

    assert export(exportable_space, "json").status_code == 200


def test_export_requires_a_known_format(service, exportable_space):
    assert export(exportable_space, "xml").status_code == 422
    with signed_in_with_authorization(authorization_on=True):
        assert client().get(f"/api/spaces/{exportable_space}/export").status_code == 422


def test_export_of_a_space_without_knowledge_base_is_404(service):
    service.write_status("no-kb-yet", {"space_id": "no-kb-yet", "status": "ANALYZING"})

    response = export("no-kb-yet", "md", authorization_on=False)

    assert response.status_code == 404
    assert response.json() == {"detail": "Space not found: no-kb-yet"}


def test_export_of_an_absent_space_is_404_when_authorization_is_off(service):
    response = export("no-such-space", "json", authorization_on=False)

    assert response.status_code == 404


def test_export_is_streamed_one_component_at_a_time(service, exportable_space, caplog):
    chunks = list(SpaceExport(service).json_chunks(exportable_space))
    component_count = read_status(service, exportable_space)["component_count"]

    assert len(chunks) == component_count + 2
    json.loads(b"".join(chunks))
    assert "space exported" in caplog.text
