import { request } from "./http";

/** The patterns that apply to a space, by source. */
export interface IgnorePatterns {
  deployment: string[];
  repository: string[];
  space: string[];
  editable: boolean;
  applies_from: "next_refresh";
}

export interface LanguagePattern {
  pattern: string;
  language: string;
}

/** The language path patterns of a space, by source, and the languages one may name. */
export interface LanguagePatterns {
  deployment: LanguagePattern[];
  space: LanguagePattern[];
  languages: string[];
  editable: boolean;
}

export const spaceSettingsApi = {
  getIgnorePatterns: (id: string) => request<IgnorePatterns>(`/spaces/${id}/ignore-patterns`),

  putIgnorePatterns: (id: string, space: string[]) =>
    request<IgnorePatterns>(`/spaces/${id}/ignore-patterns`, {
      method: "PUT",
      body: JSON.stringify({ space }),
    }),

  getLanguagePatterns: (id: string) => request<LanguagePatterns>(`/spaces/${id}/language-patterns`),

  putLanguagePatterns: (id: string, space: LanguagePattern[]) =>
    request<Pick<LanguagePatterns, "space">>(`/spaces/${id}/language-patterns`, {
      method: "PUT",
      body: JSON.stringify({ space }),
    }),
};
