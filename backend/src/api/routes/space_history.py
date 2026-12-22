"""Space history REST routes.

GET    /spaces/{id}/trend   — the size points of a space, oldest first
"""

from fastapi import APIRouter, Depends, HTTPException, Request

from ...core.config import get_positive_int
from ...service.codekb_service import CodeKBService
from ..auth import require_current_user
from ..gates import gate_read

router = APIRouter()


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
