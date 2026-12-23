import { request } from "./http";

export interface EstimateResult {
  files: number;
  estimated_input_tokens: number;
  estimated_output_tokens: number;
  /** Null when the deployment configures no prices. */
  estimated_cost: number | null;
  currency: string | null;
  estimated_seconds: number;
  assumptions: string[];
  model_id: string;
}

export interface EstimateState {
  estimate_id: string;
  state: "running" | "succeeded" | "failed";
  result: EstimateResult | null;
  error: string | null;
}

/** The estimate a space was created with, from GET /spaces/{id}/status. */
export interface SpaceEstimate {
  estimate_id: string;
  created_at: string;
  result: EstimateResult;
}

export const estimatesApi = {
  getEstimateUploadUrl: () =>
    request<{ estimate_id: string; upload_url: string; expires_in: number }>("/spaces/estimate/upload-url", {
      method: "POST",
    }),

  startEstimate: (body: { git_url: string; branch?: string } | { estimate_id: string }) =>
    request<{ estimate_id: string }>("/spaces/estimate", { method: "POST", body: JSON.stringify(body) }),

  getEstimate: (id: string) => request<EstimateState>(`/spaces/estimates/${id}`),

  cancelEstimate: (id: string) => request<void>(`/spaces/estimates/${id}`, { method: "DELETE" }),
};
