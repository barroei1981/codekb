import type { TFunction } from "i18next";
import SpaceBetween from "@cloudscape-design/components/space-between";
import Spinner from "@cloudscape-design/components/spinner";
import StatusIndicator from "@cloudscape-design/components/status-indicator";
import type { AnalysisStatus } from "../../api/client";
import { formatDuration, formatTimestamp } from "./format";

// ── Pipeline step helpers ───────────────────────────────────────────

export const PIPELINE_STEP_ORDER = ["clone", "extract", "analyze", "business_context", "summarize", "save"];
// vector_upserts only appears in older runs' history.
export const REFRESH_STEP_ORDER = [
  "clone", "unchanged", "remediate_depth", "refresh_diff", "parse_changed", "merge",
  "rebuild_call_graph", "summarize_changed", "vector_upserts", "vector_deletes",
  "stage_kb", "commit_kb", "invalidate_caches", "mark_overviews_stale",
];

export const getPipelineColumnDefs = (t: TFunction) => [
  {
    id: "step",
    header: t("spaceDetail.colStep"),
    cell: (item: { step: string; status: string }) => {
      const label = t(`spaceDetail.step.${item.step}`, { defaultValue: item.step });
      if (item.status === "completed") return <StatusIndicator type="success">{label}</StatusIndicator>;
      if (item.status === "failed") return <StatusIndicator type="error">{label}</StatusIndicator>;
      if (item.status === "in_progress") return <SpaceBetween direction="horizontal" size="xs"><Spinner size="normal" /><span>{label}</span></SpaceBetween>;
      return <StatusIndicator type="pending">{label}</StatusIndicator>;
    },
  },
  {
    id: "started",
    header: t("spaceDetail.colStarted"),
    cell: (item: { started_at?: string }) => item.started_at ? formatTimestamp(item.started_at) : "—",
  },
  {
    id: "duration",
    header: t("spaceDetail.duration"),
    cell: (item: { started_at?: string; status: string; updated_at?: string }) =>
      formatDuration(item.started_at, item.status === "in_progress" ? undefined : item.updated_at),
  },
];

/** Project a pipeline step list into ordered rows for the pipeline table,
 * dropping steps that never ran. `currentStep` (in-flight runs only) marks
 * later steps "pending" instead. */
export function buildPipelineItems(
  steps: NonNullable<AnalysisStatus["pipeline_steps"]>,
  order: string[],
  currentStep?: string,
) {
  const currentIdx = currentStep ? order.indexOf(currentStep) : -1;
  return order
    .map((stepKey, idx) => {
      const step = steps.find((s) => s.step === stepKey);
      const isPending = !step && currentIdx >= 0 && idx > currentIdx;
      return {
        step: stepKey,
        status: step?.status ?? (isPending ? "pending" : "unknown"),
        started_at: step?.started_at,
        updated_at: step?.updated_at,
      };
    })
    .filter((s) => s.status !== "unknown");
}
