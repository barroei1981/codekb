"""Space history and export REST routes.

GET    /spaces/{id}/trend                — the size points of a space, oldest first
GET    /spaces/{id}/export?format=json|md — the components and overview as a file
"""

from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import StreamingResponse

from ...core.config import get_positive_int
from ...service.codekb_service import CodeKBService, ServiceError, SpaceNotFoundError
from ...service.space_export import SpaceExport
from ..auth import require_current_user
from ..gates import gate_read

router = APIRouter()

_EXPORT_FORMATS = {
    "json": ("application/json", "json"),
    "md": ("text/markdown; charset=utf-8", "md"),
}


@router.get("/{space_id}/trend")
def get_space_trend(
    request: Request, space_id: str, _authz: None = Depends(gate_read)
) -> list[dict]:
    """The space's history points in time order, newest ``history.max_points`` at most."""
    require_current_user(request)
    codekb_service = CodeKBService.instance()
    if codekb_service.read_status(space_id) is None:
        raise HTTPException(status_code=404, detail=f"Space not found: {space_id}")
    return codekb_service.history.points(space_id, get_positive_int("history.max_points"))


@router.get("/{space_id}/export")
def export_space(
    request: Request,
    space_id: str,
    export_format: Literal["json", "md"] = Query(alias="format"),
    _authz: None = Depends(gate_read),
) -> StreamingResponse:
    """Download the space's components and overview as versioned JSON or Markdown."""
    require_current_user(request)
    exporter = SpaceExport(CodeKBService.instance())
    try:
        if export_format == "json":
            chunks = exporter.json_chunks(space_id)
        else:
            chunks = exporter.markdown_chunks(space_id)
    except SpaceNotFoundError:
        raise HTTPException(status_code=404, detail=f"Space not found: {space_id}")
    except ServiceError as error:
        raise HTTPException(status_code=error.status_code, detail=str(error))
    media_type, extension = _EXPORT_FORMATS[export_format]
    return StreamingResponse(
        chunks,
        media_type=media_type,
        headers={"Content-Disposition": f'attachment; filename="{space_id}.codekb.{extension}"'},
    )
