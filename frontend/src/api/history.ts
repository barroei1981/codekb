import { request, requestBlob } from "./http";

/** The size of a space after one successful analysis or refresh. */
export interface TrendPoint {
  time: string;
  run_kind: "analysis" | "refresh";
  commit: string | null;
  components_by_type: Record<string, number>;
  components_by_language: Record<string, number>;
  files: number;
  lines: number;
  call_graph_entries: number;
}

export type ExportFormat = "json" | "md";

export const historyApi = {
  getSpaceTrend: (id: string) => request<TrendPoint[]>(`/spaces/${id}/trend`),

  exportSpace: (id: string, format: ExportFormat) => requestBlob(`/spaces/${id}/export?format=${format}`),
};
