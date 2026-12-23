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
  can_change?: boolean;
  stop_reason?: string;
  failure_reason?: string;
  resume_pending?: boolean;
  resumed?: boolean;
}

export interface StopResponse {
  stopping: boolean;
  operation?: string;
  reason?: string;
}

export const runControlApi = {
  stopRun: (id: string) => request<StopResponse>(`/spaces/${id}/stop`, { method: "POST" }),
};
