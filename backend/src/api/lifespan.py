"""Application lifespan: the start-up work before the first request and the shutdown after the last."""

import asyncio
import logging
from collections.abc import AsyncIterator, Sequence
from contextlib import asynccontextmanager
from datetime import datetime, timezone

from fastapi import FastAPI

from ..core.language_patterns import validate_deployment_language_patterns
from ..core.llm_startup_check import probe_llm_settings
from ..mcp.server import get_mcp_session_manager
from ..service.codekb_service import CodeKBService
from ..service.pipeline_pool import pipeline_pool
from ..service.replica_jobs import PeriodicJob, ReplicaJobRunner, periodic_jobs
from ..service.run_recovery import lease_sweeper_for, mark_runs_interrupted
from ..service.source_provider import sweep_source_cache_scratch
from ..service.webhooks import webhooks_of

logger = logging.getLogger("codekb.api")

_JOB_RUNNER_STOP_TIMEOUT_SECONDS = 2


@asynccontextmanager
async def _replica_jobs_running(jobs: Sequence[PeriodicJob]) -> AsyncIterator[None]:
    """Run the periodic jobs in the background for the block; stop them, waiting briefly, after it."""
    if not jobs:
        yield
        return
    runner = ReplicaJobRunner(jobs, clock=lambda: datetime.now(timezone.utc))
    task = asyncio.create_task(runner.run_forever())
    try:
        yield
    finally:
        runner.stop()
        try:
            await asyncio.wait_for(task, timeout=_JOB_RUNNER_STOP_TIMEOUT_SECONDS)
        except asyncio.TimeoutError:
            logger.warning("replica_jobs.stop_timeout")


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    # Build the shared CodeKBService while the process is still single-threaded,
    # so the first concurrent requests can't race its lazy construction (and any
    # config error surfaces here at startup rather than on the first request).
    service = CodeKBService.instance()
    service.space_lock.follow_up_starter = webhooks_of(service).start_follow_up

    validate_deployment_language_patterns()

    # Start the pipeline pool here too, so a bad CODEKB_PIPELINE_POOL_SIZE fails
    # startup rather than every job-starting request.
    pipeline_pool()

    # Ask Bedrock whether the models accept the configured settings. Raises
    # (failing startup) only when Bedrock rejects them; any other Bedrock
    # problem is a warning, so an outage can't keep the API from starting.
    probe_llm_settings(app.state.llm_settings)

    # Reclaim leftover disk scratch. Runs before the first request.
    try:
        sweep_source_cache_scratch()
    except Exception as e:
        logger.warning(f"Startup source-cache sweep failed: {e}", exc_info=True)

    # Take over what a replica that died left behind before this one serves anything. A failure
    # here is retried by the sweeper's timer, so it must not keep the API from starting.
    try:
        await asyncio.to_thread(lease_sweeper_for(service).sweep_once)
    except Exception as e:
        logger.warning(f"Startup lease sweep failed: {e}", exc_info=True)

    session_manager = get_mcp_session_manager()
    # The flush is in finally so buffered records still reach the exporter when
    # shutdown raises — those are the records a crash needs most.
    from ..core.observability import shutdown_logging_provider

    try:
        async with _replica_jobs_running(periodic_jobs(service)):
            async with session_manager.run():
                logger.info("MCP session manager started")
                yield
            logger.info("MCP session manager stopped")
        # Pipeline threads are daemons: the process does not wait for them, so what they
        # were doing has to be recorded before it exits.
        await asyncio.to_thread(mark_runs_interrupted, service)
    finally:
        shutdown_logging_provider()
