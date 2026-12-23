"""Refuses any request botocore would send over the network, and remembers that one was tried."""

import threading
from typing import Any

from botocore.httpsession import URLLib3Session


class RealAwsCallAttempted(BaseException):
    """A test tried to reach AWS. Not an Exception, so the code under test cannot swallow it."""


REAL_AWS_CALLS: list[str] = []


def _refuse_real_aws_call(self: URLLib3Session, request: Any) -> None:
    attempt = f"{request.method} {request.url.split('?')[0]} ({threading.current_thread().name})"
    REAL_AWS_CALLS.append(attempt)
    raise RealAwsCallAttempted(attempt)


def install() -> None:
    """moto and the fakes answer before botocore sends anything, so only a real request gets here.

    Never undone: a thread that outlives the test session must still be refused.
    """
    URLLib3Session.send = _refuse_real_aws_call
