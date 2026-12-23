import { request } from "./http";

/** The operation that holds a space, from GET /spaces/{id}/status. */
export interface SpaceLockView {
  operation: string;
  since: string;
}

/** Status fields about the run that holds, held or will resume on a space. */
export interface RunStatusFields {
  lock?: SpaceLockView | null;
  /** Display hint only; the server decides on every change. */
  can_change?: boolean | null;
  stop_reason?: string | null;
  failure_reason?: string | null;
  resume_pending?: boolean | null;
  resumed?: boolean | null;
}

export interface StopResponse {
  stopping: boolean;
  operation?: string;
  reason?: string;
}

export const runControlApi = {
  stopRun: (id: string) => request<StopResponse>(`/spaces/${id}/stop`, { method: "POST" }),
};
