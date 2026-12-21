"""The name surface of ``src.service.codekb_service`` that the rest of the code base relies on.

``fixtures/characterization/codekb_service/surface.json`` records, for today's module, every
public method signature of ``CodeKBService`` (IFACE-18), the module-level names other modules
import or patch, and the private members that code outside the class reaches into. Splitting
the module must keep all of them importable from it, wherever they are defined; this is the one
test file allowed to import from it directly.
"""

import inspect
import json
from typing import Any

import pytest

from src.service import codekb_service
from src.service.codekb_service import CodeKBService
from test.characterization import GOLDEN_ROOT, assert_matches_golden

GOLDEN_MODULE = "codekb_service"
SURFACE_PATH = GOLDEN_ROOT / GOLDEN_MODULE / "surface.json"

MODULE_LEVEL_NAMES = (
    "ALLOWED_GIT_URL_SCHEMES",
    "CodeKBService",
    "HyperspaceNotFoundError",
    "OverviewInProgressError",
    "QUERYABLE_STATUSES",
    "SOURCE_CACHE_ROOT",
    "ServiceError",
    "SourceNotAvailableError",
    "SpaceBusyError",
    "SpaceLanguageSettingsView",
    "SpaceNotFoundError",
    "WORK_DIR_REFRESH",
    "_GIT_SUBPROCESS_ENV",
    "_blocked_address_category",
    "_embedded_url_token",
    "_host_in_allowlist",
    "_is_git_dir_member",
    "_resolve_host_addresses",
    "_slugify_to_space_id",
    "agent_hopper_enabled",
    "allowed_git_hosts",
    "build_git_env",
    "business_relevance_enabled",
    "generate_space_id",
    "generate_space_id_from_name",
    "get_config",
    "get_visibility",
    "git_private_addresses_allowed",
    "git_url_credentials_allowed",
    "lookup_repo_visibility",
    "overview_generation_enabled",
    "pipeline_pool",
    "resolve_git_auth",
    "resolve_repo_credential",
    "safe_extract_zip",
    "socket",
    "subprocess",
    "sweep_source_cache_scratch",
    "validate_git_host",
    "validate_git_url",
    "zip_upload_enabled",
)

PRIVATE_SEAM_NAMES = (
    "_JOB_START_FAILED",
    "_acquire_source_git",
    "_analysis_work_path",
    "_context_cache",
    "_context_cache_lock",
    "_creation_usage",
    "_fetch_remote_refs",
    "_finalize_pipeline",
    "_generate_unique_space_id",
    "_hyperspace_s3_key",
    "_instance",
    "_load_context",
    "_max_cached_spaces",
    "_max_extract_bytes",
    "_max_upload_bytes",
    "_model_metadata",
    "_overview_run_is_fresh",
    "_read_component_source",
    "_read_hyperspace_with_etag",
    "_read_status",
    "_read_status_with_etag",
    "_record_recurring_usage",
    "_resolve_analysis_language",
    "_resolve_overview_language",
    "_run_hyperspace_overview",
    "_run_pipeline",
    "_run_refresh_pipeline",
    "_run_space_overview",
    "_run_summarization",
    "_source_local_path",
    "_update_pipeline_status",
    "_upload_s3_key",
    "_vector_file_path",
    "_vector_keys_for_space",
    "_write_hyperspace",
    "_write_status",
)

SIGNATURE_PINNED_FUNCTION_NAMES = (
    "_blocked_address_category",
    "_embedded_url_token",
    "_host_in_allowlist",
    "_is_git_dir_member",
    "_resolve_host_addresses",
    "_slugify_to_space_id",
    "agent_hopper_enabled",
    "allowed_git_hosts",
    "build_git_env",
    "business_relevance_enabled",
    "generate_space_id",
    "generate_space_id_from_name",
    "git_private_addresses_allowed",
    "git_url_credentials_allowed",
    "lookup_repo_visibility",
    "overview_generation_enabled",
    "resolve_git_auth",
    "safe_extract_zip",
    "validate_git_host",
    "validate_git_url",
    "zip_upload_enabled",
)

_STAR_MARKERS = {
    inspect.Parameter.VAR_POSITIONAL: "*",
    inspect.Parameter.VAR_KEYWORD: "**",
}


def render_signature(function: Any) -> str:
    """Signature text that does not depend on how the running Python quotes annotations."""
    signature = inspect.signature(function)
    rendered: list[str] = []
    keyword_only_marked = False
    for parameter in signature.parameters.values():
        if parameter.kind is inspect.Parameter.KEYWORD_ONLY and not keyword_only_marked:
            if not any(part.startswith("*") for part in rendered):
                rendered.append("*")
            keyword_only_marked = True
        text = _STAR_MARKERS.get(parameter.kind, "") + parameter.name
        if parameter.annotation is not parameter.empty:
            text += f": {parameter.annotation}"
        if parameter.default is not parameter.empty:
            text += f" = {parameter.default!r}"
        rendered.append(text)
    returns = ""
    if signature.return_annotation is not signature.empty:
        returns = f" -> {signature.return_annotation}"
    return f"({', '.join(rendered)}){returns}"


def public_method_names() -> list[str]:
    return sorted(
        name
        for name, member in vars(CodeKBService).items()
        if not name.startswith("_")
        and (inspect.isfunction(member) or isinstance(member, (classmethod, staticmethod)))
    )


MISSING = "missing"


def private_seam_description(service: CodeKBService, name: str) -> str:
    static_member = inspect.getattr_static(CodeKBService, name, None)
    if inspect.isfunction(static_member) or isinstance(static_member, (classmethod, staticmethod)):
        return render_signature(getattr(CodeKBService, name))
    if static_member is not None or hasattr(service, name):
        return "attribute"
    return MISSING


def member_kind(member: Any) -> str:
    if inspect.isclass(member):
        return "class"
    if inspect.isfunction(member):
        return "function"
    return "other"


def public_methods_surface() -> dict[str, Any]:
    names = public_method_names()
    return {
        "public_methods": {name: render_signature(getattr(CodeKBService, name)) for name in names},
        "async_methods": [
            name for name in names if inspect.iscoroutinefunction(getattr(CodeKBService, name))
        ],
    }


def module_surface() -> dict[str, Any]:
    present = {
        name: getattr(codekb_service, name)
        for name in MODULE_LEVEL_NAMES
        if hasattr(codekb_service, name)
    }
    return {
        "module_names": sorted(present),
        "module_kinds": {name: member_kind(member) for name, member in present.items()},
        "module_function_signatures": {
            name: render_signature(present[name])
            for name in SIGNATURE_PINNED_FUNCTION_NAMES
            if name in present and inspect.isfunction(present[name])
        },
        "dunder_all": list(codekb_service.__all__),
    }


def private_seams_surface() -> dict[str, Any]:
    service = CodeKBService.instance()
    return {
        "private_seams": {
            name: private_seam_description(service, name) for name in PRIVATE_SEAM_NAMES
        }
    }


def current_surface() -> dict[str, Any]:
    return {
        "schema_version": 1,
        **public_methods_surface(),
        **module_surface(),
        **private_seams_surface(),
    }


@pytest.fixture(scope="module")
def recorded_surface() -> dict[str, Any]:
    if not SURFACE_PATH.exists():
        assert_matches_golden(GOLDEN_MODULE, "surface", current_surface())
    return json.loads(SURFACE_PATH.read_text(encoding="utf-8"))


def test_public_method_signatures_unchanged(recorded_surface):
    current = public_methods_surface()

    assert current["public_methods"] == recorded_surface["public_methods"]
    assert current["async_methods"] == recorded_surface["async_methods"]


def test_module_level_names_importable(recorded_surface):
    current = module_surface()

    assert current["module_names"] == recorded_surface["module_names"]
    assert current["module_function_signatures"] == recorded_surface["module_function_signatures"]
    assert current["module_kinds"] == recorded_surface["module_kinds"]
    assert current["dunder_all"] == recorded_surface["dunder_all"]


def test_private_seams_present(recorded_surface):
    assert private_seams_surface()["private_seams"] == recorded_surface["private_seams"]


def test_singleton_guard():
    with pytest.raises(RuntimeError, match=r"CodeKBService\.instance\(\)"):
        CodeKBService()

    first = CodeKBService.instance()

    assert CodeKBService.instance() is first
    assert isinstance(first, CodeKBService)


def test_max_decompression_ratio_is_10():
    assert CodeKBService._MAX_DECOMPRESSION_RATIO == 10
