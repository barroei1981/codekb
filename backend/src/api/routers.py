"""Registration of every API router on the application."""

from fastapi import FastAPI

from .routes import (
    agent,
    analysis,
    estimates,
    git_credentials,
    hyperspaces,
    metrics,
    query,
    run_control,
    schedules,
    search,
    spaces,
    webhooks,
)
from .routes import config as config_routes


def register_routers(app: FastAPI) -> None:
    app.include_router(estimates.router, prefix="/api/spaces", tags=["estimates"])
    app.include_router(spaces.router, prefix="/api/spaces", tags=["spaces"])
    app.include_router(analysis.router, prefix="/api/spaces", tags=["analysis"])
    app.include_router(query.router, prefix="/api/spaces", tags=["query"])
    app.include_router(run_control.router, prefix="/api/spaces", tags=["run-control"])
    app.include_router(schedules.router, prefix="/api/spaces", tags=["schedules"])
    app.include_router(webhooks.router, prefix="/api/spaces", tags=["webhooks"])
    app.include_router(webhooks.receiver_router, prefix="/api/webhooks", tags=["webhooks"])
    app.include_router(metrics.router, prefix="/api/metrics", tags=["metrics"])
    app.include_router(search.router, prefix="/api/search", tags=["search"])
    app.include_router(agent.router, prefix="/api/agent", tags=["agent"])
    app.include_router(hyperspaces.router, prefix="/api/hyperspaces", tags=["hyperspaces"])
    app.include_router(config_routes.router, prefix="/api/config", tags=["config"])
    app.include_router(
        git_credentials.router, prefix="/api/user-profile/gitcreds", tags=["gitcreds"]
    )
