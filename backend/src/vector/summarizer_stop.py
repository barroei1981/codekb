"""Ends a summarization run at its next safe point once the run was asked to stop."""

from __future__ import annotations

from typing import TYPE_CHECKING

from ..analysis.errors import RunStopped

if TYPE_CHECKING:
    from ..service.space_lock import RunControl
    from .topdown_summarizer import TopDownSummarizer

# Reported as ``stopped_early`` by a summarization that a stop request ended.
STOPPED_REASON = "stopped"


def end_summary_on_stop(summarizer: TopDownSummarizer, control: RunControl | None) -> None:
    """Make ``summarizer`` check ``control`` at progress reports and between unreported calls.

    A recovery round reports no progress, so it asks through ``stop_check``.

    Raising from the callback would leave the summarizer's thread pool waiting for every
    queued call. Setting its own stop reason instead lets the dispatch loops cancel queued
    work and return, so a stop takes effect after the calls already in flight.
    """
    if control is None:
        return
    report_progress = summarizer.on_progress

    def check_for_stop() -> None:
        try:
            control.checkpoint("summarize")
        except RunStopped:
            summarizer._stop_reason = STOPPED_REASON

    def report_then_check_for_stop(done: int, total: int) -> None:
        if report_progress is not None:
            report_progress(done, total)
        check_for_stop()

    summarizer.stop_check = check_for_stop
    summarizer.on_progress = report_then_check_for_stop
