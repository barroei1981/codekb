import { request } from "./http";

/** The patterns that apply to a space, by source. */
export interface IgnorePatterns {
  deployment: string[];
  repository: string[];
  space: string[];
  editable: boolean;
  applies_from: "next_refresh";
}

export const spaceSettingsApi = {
  getIgnorePatterns: (id: string) => request<IgnorePatterns>(`/spaces/${id}/ignore-patterns`),

  putIgnorePatterns: (id: string, space: string[]) =>
    request<IgnorePatterns>(`/spaces/${id}/ignore-patterns`, {
      method: "PUT",
      body: JSON.stringify({ space }),
    }),
};
