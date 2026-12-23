"""Registration of every API router on the application."""

from fastapi import FastAPI

from .routes import (
    admin,
    agent,
    analysis,
    audit,
    git_credentials,
    hyperspaces,
    metrics,
    query,
    run_control,
    schedules,
    search,
    space_settings,
    spaces,
)
from .routes import config as config_routes


def register_routers(app: FastAPI) -> None:
    app.include_router(spaces.router, prefix="/api/spaces", tags=["spaces"])
    app.include_router(analysis.router, prefix="/api/spaces", tags=["analysis"])
    app.include_router(query.router, prefix="/api/spaces", tags=["query"])
    app.include_router(run_control.router, prefix="/api/spaces", tags=["run-control"])
    app.include_router(schedules.router, prefix="/api/spaces", tags=["schedules"])
    app.include_router(space_settings.router, prefix="/api/spaces", tags=["space-settings"])
    app.include_router(metrics.router, prefix="/api/metrics", tags=["metrics"])
    app.include_router(search.router, prefix="/api/search", tags=["search"])
    app.include_router(agent.router, prefix="/api/agent", tags=["agent"])
    app.include_router(hyperspaces.router, prefix="/api/hyperspaces", tags=["hyperspaces"])
    app.include_router(audit.router, prefix="/api/audit", tags=["audit"])
    app.include_router(admin.router, prefix="/api/admin", tags=["admin"])
    app.include_router(config_routes.router, prefix="/api/config", tags=["config"])
    app.include_router(
        git_credentials.router, prefix="/api/user-profile/gitcreds", tags=["gitcreds"]
    )
