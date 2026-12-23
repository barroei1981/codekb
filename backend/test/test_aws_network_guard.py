"""The guard in conftest refuses a request that would leave the machine for AWS."""

import boto3.session
import pytest

from test.aws_network_guard import REAL_AWS_CALLS, RealAwsCallAttempted


def test_a_request_no_mock_answers_is_refused_and_recorded():
    client = boto3.session.Session(
        aws_access_key_id="test", aws_secret_access_key="test", region_name="us-east-1"
    ).client("s3", endpoint_url="https://unmocked.invalid")

    with pytest.raises(RealAwsCallAttempted):
        client.list_buckets()

    (attempt,) = REAL_AWS_CALLS
    assert attempt.startswith("GET https://unmocked.invalid/")
    REAL_AWS_CALLS.clear()
