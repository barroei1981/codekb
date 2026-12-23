"""The estimate job: a Git repository or an uploaded archive is estimated in the pipeline pool.

Real git runs against a local repository served under a fake remote URL, real moto S3 holds the
records, and the AWS clients other than S3 are made to fail, so a passing estimate shows that no
model and no other AWS service is needed.
"""

import io
import json
import math
import time
import zipfile
from datetime import datetime, timedelta, timezone

import boto3
import pytest

from test.config_reload_support import set_env_and_reload_config
import src.service.estimates as estimates_module
from src.analysis.git_ops import redact_git_url
from src.core.config import ConfigurationManager
from src.persistence.conditional_store import ConditionalObjectStore
from src.service.errors import PipelineCapacityError, ServiceError
from src.service.estimates import EstimateService, estimates_of
from src.service.pipeline_pool import PipelinePool, pipeline_pool
from src.service.source_provider import SOURCE_CACHE_ROOT
from test import refresh_characterization_support as support
from test.refresh_characterization_support import BUCKET, GIT_URL, TREE_V1

OWNER = "owner-sub"
STRANGER = "stranger-sub"
WAIT_TIMEOUT_SECONDS = 30
POLL_INTERVAL_SECONDS = 0.05
CREATED_AT = datetime(2026, 12, 1, 8, 0, tzinfo=timezone.utc)
# Three Python files with three functions: pricing and legacy at call depth 0, checkout at depth 1.
ESTIMATE_SETTINGS = (
    "tokens_per_description",
    "descriptions_per_function",
    "chars_per_token",
    "price_input_usd_per_million",
    "price_output_usd_per_million",
    "seconds_per_request",
    "ttl_hours",
)
ESTIMATE_ENVIRONMENT = {
    "CODEKB_ESTIMATE_TOKENS_PER_DESCRIPTION": "500",
    "CODEKB_ESTIMATE_DESCRIPTIONS_PER_FUNCTION": "2",
    "CODEKB_ESTIMATE_CHARS_PER_TOKEN": "3.5",
    "CODEKB_ESTIMATE_PRICE_INPUT_USD_PER_MILLION": "3",
    "CODEKB_ESTIMATE_PRICE_OUTPUT_USD_PER_MILLION": "15",
    "CODEKB_ESTIMATE_SECONDS_PER_REQUEST": "4.5",
    "CODEKB_ESTIMATE_TTL_HOURS": "12",
}
PYTHON_TREE = {path: text for path, text in TREE_V1.items() if path.endswith(".py")}

service = pytest.fixture(support.get_service)
git_remote = pytest.fixture(support.serve_git_url_from_local_repository)
source_cache_cleanup = pytest.fixture(autouse=True)(
    support.discard_source_cache_entries_created_by_the_test
)


class FakeClock:
    def __init__(self) -> None:
        self.now = CREATED_AT

    def __call__(self) -> datetime:
        return self.now


@pytest.fixture(autouse=True)
def no_estimate_objects_between_tests(service):
    """The mocked bucket is shared by the whole session."""

    def remove_all() -> None:
        for key in stored_keys(service):
            service.kb_manager.s3_client.delete_object(Bucket=BUCKET, Key=key)

    remove_all()
    yield
    remove_all()


@pytest.fixture
def clock() -> FakeClock:
    return FakeClock()


@pytest.fixture
def estimates(service, clock) -> EstimateService:
    return EstimateService.from_facade(service, clock=clock)


@pytest.fixture
def estimate_config(monkeypatch) -> dict:
    """Overrides for the estimate settings; everything else reads the shipped defaults."""
    overrides: dict = {}
    read_config = estimates_module.get_config
    read_positive_int = estimates_module.get_positive_int
    monkeypatch.setattr(
        estimates_module,
        "get_config",
        lambda key, default=None: overrides.get(key, read_config(key, default)),
    )
    monkeypatch.setattr(
        estimates_module,
        "get_positive_int",
        lambda key: overrides.get(key, read_positive_int(key)),
    )
    return overrides


@pytest.fixture
def only_s3_is_reachable(service, monkeypatch, mock_bedrock_runtime):
    """Any AWS client other than S3 fails, and the model would be seen if it were called."""
    mock_bedrock_runtime.invoke_model.reset_mock()
    build_client = boto3.client

    def build_only_s3(service_name, *args, **kwargs):
        if service_name != "s3":
            raise AssertionError(f"the estimate built an AWS client for {service_name}")
        return build_client(service_name, *args, **kwargs)

    monkeypatch.setattr(boto3, "client", build_only_s3)
    yield
    mock_bedrock_runtime.invoke_model.assert_not_called()


def wait_for_end(estimates: EstimateService, estimate_id: str, owner: str = OWNER) -> dict:
    """Poll until the estimate leaves ``running``, then until its worker has left the pool."""
    deadline = time.monotonic() + WAIT_TIMEOUT_SECONDS
    answer = estimates.get(estimate_id, owner)
    while answer is not None and answer["state"] == "running":
        if time.monotonic() > deadline:
            pytest.fail(f"estimate {estimate_id} did not finish in time: {answer}")
        time.sleep(POLL_INTERVAL_SECONDS)
        answer = estimates.get(estimate_id, owner)
    while pipeline_pool().in_use and time.monotonic() < deadline:
        time.sleep(POLL_INTERVAL_SECONDS)
    assert answer is not None
    return answer


def archive_of(tree: dict[str, str], root_folder: str | None = "project") -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        for relative, text in tree.items():
            archive.writestr(f"{root_folder}/{relative}" if root_folder else relative, text)
    return buffer.getvalue()


def stage_archive(service, estimate_id: str, archive_bytes: bytes) -> None:
    service.kb_manager.s3_client.put_object(
        Bucket=BUCKET, Key=f"estimates/{estimate_id}/source.zip", Body=archive_bytes
    )


def stored_keys(service) -> set[str]:
    listing = service.kb_manager.s3_client.list_objects_v2(Bucket=BUCKET, Prefix="estimates/")
    return {entry["Key"] for entry in listing.get("Contents", [])}


def leftover_working_trees() -> list[str]:
    return sorted(entry.name for entry in SOURCE_CACHE_ROOT.glob("estimate-*"))


def test_git_estimate_reports_files_tokens_cost_duration(
    service, estimates, git_remote, estimate_config, only_s3_is_reachable
):
    estimate_config.update(
        {
            "estimates.price_input_usd_per_million": 3.0,
            "estimates.price_output_usd_per_million": 15.0,
            "estimates.seconds_per_request": 6.0,
            "summarization.concurrency": 1,
        }
    )
    git_remote.commit(PYTHON_TREE, "first version")

    started = estimates.start_git(GIT_URL, "main", OWNER, None)
    answer = wait_for_end(estimates, started["estimate_id"])

    assert started["state"] == "running"
    assert answer["state"] == "succeeded", answer
    result = answer["result"]
    assert set(result) == {
        "files",
        "estimated_input_tokens",
        "estimated_output_tokens",
        "estimated_cost",
        "currency",
        "estimated_seconds",
        "assumptions",
        "model_id",
    }
    assert result["files"] == 3
    assert result["estimated_output_tokens"] == 3 * 300
    assert result["estimated_input_tokens"] > 0
    expected_cost = round(
        result["estimated_input_tokens"] * 3.0 / 1e6
        + result["estimated_output_tokens"] * 15.0 / 1e6,
        6,
    )
    assert (result["estimated_cost"], result["currency"]) == (expected_cost, "USD")
    # Two requests: the three functions sit at depths 0 and 1, which are batched separately.
    assert result["estimated_seconds"] == 2 * 6
    assert result["model_id"]
    assert "2 requests" in " ".join(result["assumptions"])
    assert leftover_working_trees() == []


def test_the_cost_is_left_out_when_no_prices_are_configured(
    service, estimates, git_remote, estimate_config
):
    git_remote.commit(PYTHON_TREE, "first version")

    answer = wait_for_end(
        estimates, estimates.start_git(GIT_URL, "main", OWNER, None)["estimate_id"]
    )

    result = answer["result"]
    assert (result["estimated_cost"], result["currency"]) == (None, None)
    assert any("prices not configured" in line for line in result["assumptions"])


def test_the_duration_divides_the_requests_by_the_summarization_concurrency(
    service, estimates, git_remote, estimate_config
):
    estimate_config.update({"estimates.seconds_per_request": 5.0, "summarization.concurrency": 2})
    git_remote.commit(PYTHON_TREE, "first version")

    answer = wait_for_end(
        estimates, estimates.start_git(GIT_URL, "main", OWNER, None)["estimate_id"]
    )

    assert answer["result"]["estimated_seconds"] == math.ceil(2 * 5.0 / 2)


def test_a_failed_clone_ends_failed_without_the_url_or_the_git_output(
    service, estimates, git_remote, estimate_config
):
    answer = wait_for_end(
        estimates,
        estimates.start_git(GIT_URL, "no-such-branch", OWNER, None)["estimate_id"],
    )

    assert answer["state"] == "failed"
    assert answer["result"] is None
    assert "Git clone failed" in answer["error"]
    assert GIT_URL not in answer["error"]
    assert leftover_working_trees() == []


def test_the_record_keeps_no_identity_in_its_key_and_the_url_without_credentials(
    service, estimates, git_remote
):
    git_remote.commit(PYTHON_TREE, "first version")
    estimate_id = estimates.start_git(GIT_URL, "main", OWNER, None)["estimate_id"]
    wait_for_end(estimates, estimate_id)

    (key,) = stored_keys(service)
    record = json.loads(
        service.kb_manager.s3_client.get_object(Bucket=BUCKET, Key=key)["Body"].read()
    )
    assert key == f"estimates/{estimate_id}.json"
    assert record["source"] == {"type": "git", "git_url": redact_git_url(GIT_URL), "branch": "main"}
    assert record["owner_sub"] == OWNER
    assert record["schema_version"] == 1


def test_an_estimate_is_not_readable_by_another_caller(service, estimates, git_remote):
    git_remote.commit(PYTHON_TREE, "first version")
    estimate_id = estimates.start_git(GIT_URL, "main", OWNER, None)["estimate_id"]
    wait_for_end(estimates, estimate_id)

    assert estimates.get(estimate_id, STRANGER) is None
    assert estimates.get("0" * 32, OWNER) is None
    assert estimates.get("../spaces/other", OWNER) is None


def test_upload_estimate_owner_only(service, estimates, estimate_config, only_s3_is_reachable):
    handed_out = estimates.upload_url(OWNER)
    estimate_id = handed_out["estimate_id"]
    stage_archive(service, estimate_id, archive_of(PYTHON_TREE))

    assert handed_out["expires_in"] == 3600
    assert f"estimates/{estimate_id}/source.zip" in handed_out["upload_url"]
    with pytest.raises(ServiceError) as refused:
        estimates.start_upload(estimate_id, STRANGER)
    assert refused.value.status_code == 404
    assert estimates.get(estimate_id, STRANGER) is None

    assert estimates.start_upload(estimate_id, OWNER) == {
        "estimate_id": estimate_id,
        "state": "running",
    }
    answer = wait_for_end(estimates, estimate_id)

    assert answer["state"] == "succeeded", answer
    assert answer["result"]["files"] == 3
    assert leftover_working_trees() == []


def test_an_uploaded_archive_with_one_root_folder_is_scanned_from_its_contents(service, estimates):
    flat = estimates.upload_url(OWNER)["estimate_id"]
    stage_archive(service, flat, archive_of(PYTHON_TREE, root_folder=None))
    wrapped = estimates.upload_url(OWNER)["estimate_id"]
    stage_archive(service, wrapped, archive_of(PYTHON_TREE, root_folder="project"))

    estimates.start_upload(flat, OWNER)
    flat_answer = wait_for_end(estimates, flat)
    estimates.start_upload(wrapped, OWNER)
    wrapped_answer = wait_for_end(estimates, wrapped)

    assert flat_answer["result"] == wrapped_answer["result"]


def test_an_upload_that_was_never_sent_is_refused_and_can_be_started_again(service, estimates):
    estimate_id = estimates.upload_url(OWNER)["estimate_id"]

    with pytest.raises(ServiceError, match="Upload not found"):
        estimates.start_upload(estimate_id, OWNER)
    stage_archive(service, estimate_id, archive_of(PYTHON_TREE))
    estimates.start_upload(estimate_id, OWNER)

    assert wait_for_end(estimates, estimate_id)["state"] == "succeeded"


def test_an_oversized_upload_is_refused_and_removed(service, estimates, monkeypatch):
    estimate_id = estimates.upload_url(OWNER)["estimate_id"]
    stage_archive(service, estimate_id, archive_of(PYTHON_TREE))
    monkeypatch.setattr(service, "_max_upload_bytes", lambda: 10)

    with pytest.raises(ServiceError, match="too large"):
        estimates.start_upload(estimate_id, OWNER)

    assert f"estimates/{estimate_id}/source.zip" not in stored_keys(service)


def test_a_started_upload_cannot_be_started_twice(service, estimates):
    estimate_id = estimates.upload_url(OWNER)["estimate_id"]
    stage_archive(service, estimate_id, archive_of(PYTHON_TREE))
    estimates.start_upload(estimate_id, OWNER)

    with pytest.raises(ServiceError) as refused:
        estimates.start_upload(estimate_id, OWNER)
    wait_for_end(estimates, estimate_id)

    assert refused.value.status_code == 409


def test_an_archive_with_an_unsafe_member_ends_failed(service, estimates):
    estimate_id = estimates.upload_url(OWNER)["estimate_id"]
    stage_archive(service, estimate_id, archive_of({"../escape.py": "x = 1\n"}, root_folder=None))
    estimates.start_upload(estimate_id, OWNER)

    answer = wait_for_end(estimates, estimate_id)

    assert answer["state"] == "failed"
    assert answer["error"].startswith("Invalid zip file")
    assert f"estimates/{estimate_id}/source.zip" not in stored_keys(service)
    assert leftover_working_trees() == []


def test_cancel_deletes_record_and_archive(service, estimates):
    estimate_id = estimates.upload_url(OWNER)["estimate_id"]
    stage_archive(service, estimate_id, archive_of(PYTHON_TREE))
    assert stored_keys(service) == {
        f"estimates/{estimate_id}.json",
        f"estimates/{estimate_id}/source.zip",
    }

    estimates.cancel(estimate_id, OWNER)
    estimates.cancel(estimate_id, OWNER)

    assert stored_keys(service) == set()
    assert estimates.get(estimate_id, OWNER) is None


def test_cancel_by_another_caller_changes_nothing(service, estimates):
    estimate_id = estimates.upload_url(OWNER)["estimate_id"]

    estimates.cancel(estimate_id, STRANGER)

    assert estimates.get(estimate_id, OWNER)["state"] == "awaiting_upload"


def test_a_cancel_while_the_job_runs_leaves_no_record_behind(
    service, estimates, git_remote, monkeypatch
):
    git_remote.commit(PYTHON_TREE, "first version")
    real_estimate = estimates_module.estimate_summarization
    estimate_ids: list[str] = []

    def cancel_then_estimate(directory, settings):
        estimates.cancel(estimate_ids[0], OWNER)
        return real_estimate(directory, settings)

    monkeypatch.setattr(estimates_module, "estimate_summarization", cancel_then_estimate)
    estimate_ids.append(estimates.start_git(GIT_URL, "main", OWNER, None)["estimate_id"])
    deadline = time.monotonic() + WAIT_TIMEOUT_SECONDS
    while pipeline_pool().in_use and time.monotonic() < deadline:
        time.sleep(POLL_INTERVAL_SECONDS)

    assert stored_keys(service) == set()


def test_interrupted_job_reads_failed(service, estimates, clock):
    estimate_id = estimates.upload_url(OWNER)["estimate_id"]
    key = f"estimates/{estimate_id}.json"
    store = ConditionalObjectStore(service.kb_manager.s3_client, BUCKET)
    record, etag = store.read_json(key)
    store.replace_json(key, {**record, "state": "running"}, etag)

    assert estimates.get(estimate_id, OWNER)["state"] == "running"
    clock.now = CREATED_AT + timedelta(hours=24, seconds=1)
    answer = estimates.get(estimate_id, OWNER)

    assert (answer["state"], answer["error"]) == ("failed", "estimate interrupted")


def test_an_expired_finished_estimate_reads_as_gone(service, estimates, git_remote, clock):
    git_remote.commit(PYTHON_TREE, "first version")
    estimate_id = estimates.start_git(GIT_URL, "main", OWNER, None)["estimate_id"]
    assert wait_for_end(estimates, estimate_id)["state"] == "succeeded"

    clock.now = CREATED_AT + timedelta(hours=24, seconds=1)

    assert estimates.get(estimate_id, OWNER) is None


def test_the_ttl_setting_sets_the_expiry(service, estimates, estimate_config, git_remote, clock):
    estimate_config["estimates.ttl_hours"] = 2
    git_remote.commit(PYTHON_TREE, "first version")
    estimate_id = estimates.start_git(GIT_URL, "main", OWNER, None)["estimate_id"]
    wait_for_end(estimates, estimate_id)

    clock.now = CREATED_AT + timedelta(hours=1, minutes=59)
    assert estimates.get(estimate_id, OWNER) is not None
    clock.now = CREATED_AT + timedelta(hours=2, seconds=1)
    assert estimates.get(estimate_id, OWNER) is None


def test_a_full_pool_refuses_the_estimate_and_leaves_nothing_behind(
    service, estimates, git_remote, monkeypatch
):
    git_remote.commit(PYTHON_TREE, "first version")
    full_pool = PipelinePool(1)
    monkeypatch.setattr(estimates_module, "pipeline_pool", lambda: full_pool)

    with full_pool.reserve("analysis", "busy"):
        with pytest.raises(PipelineCapacityError):
            estimates.start_git(GIT_URL, "main", OWNER, None)

    assert stored_keys(service) == set()


def test_an_estimate_runs_in_the_pipeline_pool_under_the_estimate_kind(
    service, estimates, git_remote, monkeypatch
):
    git_remote.commit(PYTHON_TREE, "first version")
    reserved: list[tuple[str, str | None]] = []
    real_pool = pipeline_pool()

    class RecordingPool:
        def reserve(self, kind, target=None):
            reserved.append((kind, target))
            return real_pool.reserve(kind, target)

    monkeypatch.setattr(estimates_module, "pipeline_pool", lambda: RecordingPool())

    estimate_id = estimates.start_git(GIT_URL, "main", OWNER, None)["estimate_id"]
    wait_for_end(estimates, estimate_id)

    assert reserved == [("estimate", estimate_id)]


def test_a_url_outside_the_allowed_hosts_is_refused_before_anything_is_stored(
    service, estimates, monkeypatch
):
    set_env_and_reload_config(monkeypatch, "CODEKB_ALLOWED_GIT_HOSTS", "git.example.test")

    with pytest.raises(ServiceError):
        estimates.start_git("https://elsewhere.example.org/team/repo.git", "main", OWNER, None)

    assert stored_keys(service) == set()


def test_estimates_of_returns_one_service_per_facade(service):
    assert estimates_of(service) is estimates_of(service)
    assert isinstance(estimates_of(service), EstimateService)


def test_the_estimate_settings_ship_with_their_defaults():
    manager = ConfigurationManager()
    manager.load_configuration()

    assert [manager.get_config_value(f"estimates.{name}") for name in ESTIMATE_SETTINGS] == [
        300,
        1.0,
        None,
        None,
        None,
        6.0,
        24,
    ]


def test_every_estimate_setting_has_an_environment_variable(monkeypatch):
    for variable, value in ESTIMATE_ENVIRONMENT.items():
        monkeypatch.setenv(variable, value)
    manager = ConfigurationManager()
    manager.load_configuration()

    assert [manager.get_config_value(f"estimates.{name}") for name in ESTIMATE_SETTINGS] == [
        500,
        2.0,
        3.5,
        3.0,
        15.0,
        4.5,
        12,
    ]
