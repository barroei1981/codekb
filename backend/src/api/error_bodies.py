"""Response bodies shared by the routes that can refuse a request."""

from fastapi.responses import JSONResponse

from ..service.errors import SpaceBusyError


def space_busy_response(error: SpaceBusyError) -> JSONResponse:
    """The 409 body of a request refused because another operation holds the space."""
    return JSONResponse(
        status_code=409,
        content={
            "detail": str(error),
            "reason": "space_busy",
            "operation": error.operation,
            "since": error.since,
        },
    )
