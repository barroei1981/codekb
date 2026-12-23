import { request } from "./http";

export interface SpaceModel {
  model_id: string | null;
  effective_model_id: string;
}

export const modelsApi = {
  updateSpaceSettings: (id: string, body: { model_id?: string | null }) =>
    request<SpaceModel>(`/spaces/${id}/settings`, { method: "PUT", body: JSON.stringify(body) }),
};
