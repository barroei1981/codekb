import { getAccessToken, getUser } from '../auth';

export const API_BASE =
  (import.meta.env.VITE_API_URL as string) || `${import.meta.env.BASE_URL.replace(/\/+$/, '')}/api`;

/** One rejected line of a submitted list, by its 1-based position. */
export interface InvalidLine {
  line: number;
  reason: string;
}

/** One rejected entry of a submitted list, by its 0-based position. */
export interface InvalidEntry {
  index: number;
  reason: string;
}

/**
 * A failed API response, carrying the HTTP status and — for authorization
 * failures — the body `error` code and its extras. The space-authorization
 * backend returns `{error, message, ...}` (not FastAPI's `detail`), so UIs can
 * branch on `code`: `read_denied` → no-access, `git_credentials_expired` →
 * reconnect prompt, `write_denied`/`repo_read_denied` → not-allowed,
 * `hyperspace_access_denied` → names `inaccessibleSpaceIds`,
 * `authorization_unavailable` → transient "try again" (503).
 *
 * A 401 carrying a `code` is an authorization denial, not an auth failure — the
 * caller must NOT refresh the token or log out; it should stop polling.
 */
export class ApiError extends Error {
  status: number;
  code?: string;
  provider?: string;
  /** Why a request was refused when it is not an authorization decision, e.g. "space_busy". */
  reason?: string;
  /** The operation holding the space, on a space_busy refusal. */
  operation?: string;
  updateUrl?: string;
  invalidLines?: InvalidLine[];
  invalidEntries?: InvalidEntry[];
  inaccessibleSpaceIds?: string[];
  retryAfter?: number;

  constructor(status: number, body: Record<string, any>, retryAfter?: number) {
    super(body?.message || body?.detail || `HTTP ${status}`);
    this.name = "ApiError";
    this.status = status;
    this.code = body?.error;
    this.provider = body?.provider;
    this.reason = body?.reason;
    this.operation = body?.operation;
    this.updateUrl = body?.update_url;
    this.invalidLines = body?.invalid_lines;
    this.invalidEntries = body?.invalid_entries;
    this.inaccessibleSpaceIds = body?.inaccessible_space_ids;
    this.retryAfter = retryAfter;
  }

  /** True when this is an authorization decision (has a body `error` code). */
  get isAuthz(): boolean {
    return typeof this.code === "string" && this.code.length > 0;
  }

  /** True when the caller's git token expired/was revoked (needs reconnect). */
  get isExpiredCredentials(): boolean {
    return this.code === "git_credentials_expired";
  }

  /** True when git permissions couldn't be checked (provider down, 503) — transient. */
  get isAuthorizationUnavailable(): boolean {
    return this.code === "authorization_unavailable";
  }

  /** User-facing message, naming the inaccessible spaces when the body carries them. */
  get displayMessage(): string {
    if (this.inaccessibleSpaceIds && this.inaccessibleSpaceIds.length > 0) {
      return `${this.message} Inaccessible spaces: ${this.inaccessibleSpaceIds.join(", ")}.`;
    }
    return this.message;
  }
}

/** Build an ApiError from a non-OK response, reading its JSON body once.
 *  Exported for call sites that bypass `request()` (e.g. the agent SSE stream). */
export async function errorFromResponse(res: Response): Promise<ApiError> {
  const body = await res.json().catch(() => ({}));
  const retryAfterHeader = res.headers.get("Retry-After");
  const retryAfter = retryAfterHeader ? Number(retryAfterHeader) : undefined;
  return new ApiError(res.status, body, Number.isNaN(retryAfter) ? undefined : retryAfter);
}

/** The headers that identify the caller. */
export function authHeaders(): Record<string, string> {
  const headers: Record<string, string> = {};
  const token = getAccessToken();
  if (token) {
    // Standard RFC 6750 Bearer scheme. The hosted deployment has no edge
    // authorizer — the container verifies the JWT (see api/auth.py verify_token,
    // which accepts "Bearer <jwt>" or a bare JWT).
    headers["Authorization"] = `Bearer ${token}`;
  }
  const user = getUser();
  if (user?.email) {
    headers["X-User-Identity"] = user.email;
  }
  return headers;
}

export async function request<T>(path: string, options?: RequestInit): Promise<T> {
  const res = await fetch(`${API_BASE}${path}`, {
    headers: { "Content-Type": "application/json", ...authHeaders() },
    ...options,
  });
  if (!res.ok) {
    throw await errorFromResponse(res);
  }
  return res.status === 204 ? (undefined as T) : res.json();
}

/** A GET whose answer is a file rather than JSON. */
export async function requestBlob(path: string): Promise<Blob> {
  const res = await fetch(`${API_BASE}${path}`, { headers: authHeaders() });
  if (!res.ok) {
    throw await errorFromResponse(res);
  }
  return res.blob();
}
