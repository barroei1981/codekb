"""Characterization of CodeKBService (IFACE-18): queries, hyperspaces, overview and delete.

Same approach as ``test_characterization_codekb_service.py``: call through
``CodeKBService.instance()`` over a READY space and compare with goldens under
``fixtures/characterization/codekb_service/``.
"""

import asyncio
from unittest.mock import patch

import pytest

from test import codekb_service_characterization_support as support
from test.codekb_service_characterization_support import (
    FakeStrandsAgent,
    assert_case,
    component_id,
    snapshot_space,
    wait_for_overview,
)

isolated_vector_store = pytest.fixture(autouse=True)(support.isolate_vector_store)
source_cache_cleanup = pytest.fixture(autouse=True)(
    support.discard_source_cache_entries_created_by_the_test
)
describing_bedrock = pytest.fixture(autouse=True)(support.describe_components_with_fake_bedrock)
service = pytest.fixture(support.get_service)
ready_space = pytest.fixture(support.create_ready_space)


def test_catalog_queries_over_a_ready_space(service, ready_space):
    process = component_id(service, ready_space, ".Calculator.process_with_nested", "python")
    all_components = service.list_components(ready_space)
    knowledge_base = service.get_knowledge_base_raw(ready_space)

    assert_case(
        "queries_catalog",
        "CodeKBService.list_spaces+get_space+get_knowledge_base_raw+find_component+search_components"
        "+list_components+get_stats",
        {
            "list_spaces": [
                entry for entry in service.list_spaces() if entry["space_id"] == ready_space
            ],
            "get_space": service.get_space(ready_space),
            "knowledge_base_keys": sorted(knowledge_base),
            "knowledge_base_component_count": len(knowledge_base["components"]),
            "find_component": service.find_component(ready_space, process),
            "find_component_unknown": service.find_component(ready_space, "no-such-component"),
            "search_components": service.search_components(ready_space, "*process*"),
            "search_components_by_type": service.search_components(ready_space, "*", "class"),
            "search_components_unknown_type": service.search_components(ready_space, "*", "bogus"),
            "list_components_by_type": service.list_components(ready_space, "class"),
            "list_components_ids": [
                (component["id"], component["type"]) for component in all_components
            ],
            "get_stats": service.get_stats(ready_space),
        },
        {ready_space: "<space-id>"},
    )


def test_flow_queries_over_a_ready_space(service, ready_space):
    process = component_id(service, ready_space, ".Calculator.process_with_nested", "python")
    constant = component_id(service, ready_space, ".MAX_RETRIES", "python")

    assert_case(
        "queries_flow",
        "CodeKBService.trace_flow+show_dependencies+get_call_graph_with_source+get_max_depth"
        "+get_call_depths+get_components_by_depth",
        {
            "trace_flow": service.trace_flow(ready_space, process, 3),
            "trace_flow_unknown": service.trace_flow(ready_space, "no-such-component"),
            "show_dependencies": service.show_dependencies(ready_space, process),
            "get_call_graph_with_source": service.get_call_graph_with_source(
                ready_space, process, 2
            ),
            "get_call_graph_with_source_diagnosed_for_constant": list(
                service.get_call_graph_with_source_diagnosed(ready_space, constant, 2)
            ),
            "get_max_depth": service.get_max_depth(ready_space),
            "get_call_depths": service.get_call_depths(ready_space),
            "get_components_by_depth": {
                str(depth): sorted(service.get_components_by_depth(ready_space, depth))
                for depth in range(service.get_max_depth(ready_space) + 1)
            },
        },
        {ready_space: "<space-id>"},
    )


def test_vector_and_source_queries_over_a_ready_space(service, ready_space):
    process = component_id(service, ready_space, ".Calculator.process_with_nested", "python")

    assert_case(
        "queries_vectors_and_source",
        "CodeKBService.semantic_search+get_vector_description+get_vector_descriptions"
        "+get_business_relevance_tier+read_source+read_space_language_settings",
        {
            "semantic_search": service.semantic_search("nested processing", 3, ready_space),
            "get_vector_description": service.get_vector_description(ready_space, process),
            "get_vector_descriptions": service.get_vector_descriptions(
                ready_space, [process, "no-such-component"]
            ),
            "get_business_relevance_tier": service.get_business_relevance_tier(
                ready_space, process
            ),
            "read_source": service.read_source(ready_space, "parser_test_python.py")[:200],
            "read_space_language_settings": service.read_space_language_settings(
                ready_space
            )._asdict(),
        },
        {ready_space: "<space-id>"},
    )


def test_hyperspace_lifecycle(service, ready_space):
    created = service.create_hyperspace(
        "char-hyperspace", [ready_space], created_by="characterizer"
    )
    hyperspace_id = created["hyperspace_id"]
    placeholders = {ready_space: "<space-id>", hyperspace_id: "<hyperspace-id>"}

    read_config = service.read_hyperspace_config(hyperspace_id)
    fetched = service.get_hyperspace(hyperspace_id)
    listed = [
        entry for entry in service.list_hyperspaces() if entry["hyperspace_id"] == hyperspace_id
    ]
    updated = service.update_hyperspace(hyperspace_id, [ready_space], updated_by="characterizer")
    deleted = service.delete_hyperspace(hyperspace_id)

    assert_case(
        "hyperspaces",
        "CodeKBService.create_hyperspace+read_hyperspace_config+get_hyperspace+list_hyperspaces"
        "+update_hyperspace+delete_hyperspace",
        {
            "create_hyperspace": created,
            "read_hyperspace_config": read_config,
            "get_hyperspace": fetched,
            "list_hyperspaces": listed,
            "update_hyperspace": updated,
            "delete_hyperspace": deleted,
            "read_after_delete": service.read_hyperspace_config(hyperspace_id),
        },
        placeholders,
    )


def test_space_overview_with_fake_model(service, ready_space):
    with (
        patch("src.vector.overview_common.Agent", FakeStrandsAgent),
        patch("src.vector.space_overview_generator.Agent", FakeStrandsAgent),
        patch("src.vector.overview_common.OverviewGeneratorBase._create_model", return_value=None),
    ):
        started = service.start_overview_generation(ready_space)
        final_status = wait_for_overview(service, ready_space)

    assert final_status["overview_status"] == "completed", final_status
    assert_case(
        "overview",
        "CodeKBService.start_overview_generation+get_space_overview_document",
        {
            "start_overview_generation": started,
            "final_status": final_status,
            "business_overview": service.get_space_overview_document(
                ready_space, "business_overview"
            ),
        },
        {ready_space: "<space-id>"},
        s3_objects={
            key: body
            for key, body in snapshot_space(service, ready_space).items()
            if "/docs/" in key
        },
    )


def test_delete_space_removes_everything_and_invalidates_hyperspaces(
    service, ready_space, isolated_vector_store
):
    hyperspace_id = service.create_hyperspace("char-doomed", [ready_space])["hyperspace_id"]
    vectors_before = len(isolated_vector_store)
    snapshot_before = sorted(snapshot_space(service, ready_space))

    service.mark_space_deleting(ready_space)
    marked_status = service.read_status(ready_space)
    deleted = asyncio.run(service.delete_space(ready_space))

    assert_case(
        "delete",
        "CodeKBService.mark_space_deleting+delete_space",
        {
            "keys_before_delete": snapshot_before,
            "vectors_before_delete": vectors_before,
            "status_after_mark": marked_status,
            "delete_space": deleted,
            "keys_after_delete": sorted(snapshot_space(service, ready_space)),
            "vectors_after_delete": len(isolated_vector_store),
            "hyperspace_after_delete": service.read_hyperspace_config(hyperspace_id),
        },
        {ready_space: "<space-id>", hyperspace_id: "<hyperspace-id>"},
    )
    service.delete_hyperspace(hyperspace_id)
