import type { TFunction } from "i18next";
import type { SpaceSummary } from "../../api/client";

// Parse the host from a Git URL for a client-side allowlist hint. Returns null
// for values we can't parse (e.g. scp-style git@host:path) — those are left to
// the server, which is the authoritative check.
export function extractGitHost(url: string): string | null {
  try {
    return new URL(url.trim()).hostname.toLowerCase().replace(/^\[|\]$/g, "");
  } catch {
    return null;
  }
}

// Mirror of the backend match: exact host or dotted-subdomain, case-insensitive.
export function hostInAllowlist(host: string, hosts: string[]): boolean {
  return hosts.some((a) => {
    const allowed = a.toLowerCase();
    return host === allowed || host.endsWith("." + allowed);
  });
}

// Turn the server's raw allowlist/SSRF rejection into a user-facing message.
export function friendlyGitError(msg: string, hosts: string[] | null, t: TFunction): string {
  const allowed = hosts && hosts.length ? ` ${t("createSpace.allowedHosts", { hosts: hosts.join(", ") })}` : "";
  if (/No Git hosts are permitted/i.test(msg)) {
    return t("createSpace.errUrlDisabled");
  }
  if (/allowed Git hosts list/i.test(msg)) {
    return `${t("createSpace.errHostNotPermitted")}${allowed}`;
  }
  if (/cloud metadata service|loopback, link-local/i.test(msg)) {
    return t("createSpace.errInternalAddress");
  }
  return msg;
}

// True if an http(s) URL embeds credentials (user:pass@ or token@host). The
// normal SSH form git@host:path is not flagged — that "git" is a user name, not
// a secret. Credentials belong in a saved connection, never in the URL.
export function gitUrlHasEmbeddedCredentials(url: string): boolean {
  try {
    const u = new URL(url.trim());
    if (u.protocol === "http:" || u.protocol === "https:") {
      return u.username !== "" || u.password !== "";
    }
  } catch {
    // Not a parseable absolute URL (scp-style etc.) — leave it to the server.
  }
  return false;
}

// Mirrors the backend's `_slugify_to_space_id` (without the random suffix).
function slugifySpaceName(raw: string): string {
  return raw
    .toLowerCase()
    .replace(/[^a-z0-9]+/g, "-")
    .replace(/^-+|-+$/g, "")
    .slice(0, 54);
}

// Mirrors Python's `Path(...).stem`, which the backend uses to drop the
// extension from the repo segment: the final ".suffix" is removed whatever it
// is (".git", ".io", ".js"), while dotfiles (".gitignore") and names ending in
// a dot are left untouched.
function stripLastExtension(segment: string): string {
  const dot = segment.lastIndexOf(".");
  return dot > 0 && dot < segment.length - 1 ? segment.slice(0, dot) : segment;
}

// Derive a space name from a Git clone URL's repository segment, mirroring the
// backend's `generate_space_id`. Returns "" when there's no repo segment yet.
export function deriveSpaceNameFromGitUrl(url: string): string {
  let path = url.trim().replace(/\/+$/, "");
  if (!path) return "";
  try {
    path = new URL(path).pathname;
  } catch {
    // scp-style (git@host:org/repo.git): keep the part after the last colon.
    const colon = path.lastIndexOf(":");
    if (colon !== -1) path = path.slice(colon + 1);
  }
  const lastSegment = path.split("/").filter(Boolean).pop() ?? "";
  return slugifySpaceName(stripLastExtension(lastSegment));
}

// Reduce a Git URL to a canonical `host/path` identity so equivalent forms —
// SSH vs HTTPS, embedded credentials, a trailing ".git" or slash, host casing —
// compare equal. Used only for the advisory "already indexed?" hint, so it is
// intentionally broad: branch is not part of the identity. Returns "" for
// values we can't resolve to a host + path (the hint simply won't fire).
export function canonicalizeGitUrl(url: string): string {
  const raw = (url ?? "").trim();
  if (!raw) return "";
  let host = "";
  let path = "";
  try {
    if (!raw.includes("://")) {
      // scp-style (git@host:org/repo.git): host before the colon, path after.
      const m = raw.match(/^(?:[^@/]+@)?([^/:]+):(.+)$/);
      if (!m) return "";
      host = m[1];
      path = m[2];
    } else {
      const u = new URL(raw);
      host = u.hostname;
      path = u.pathname;
    }
  } catch {
    return "";
  }
  path = path.replace(/^\/+|\/+$/g, "");
  if (path.toLowerCase().endsWith(".git")) path = path.slice(0, -4);
  path = path.replace(/^\/+|\/+$/g, "");
  if (!host || !path) return "";
  return `${host}/${path}`.toLowerCase();
}

// Spaces whose repository matches `gitUrl` (canonical, URL-only match). Deleted
// (NOT_FOUND) and upload-sourced spaces are excluded. Sorted so a reusable
// (READY) space comes first, then newest, so the best candidate leads.
export function findDuplicateSpaces(spaces: SpaceSummary[], gitUrl: string): SpaceSummary[] {
  const target = canonicalizeGitUrl(gitUrl);
  if (!target) return [];
  return spaces
    .filter(
      (s) =>
        s.source_type !== "upload" &&
        s.status !== "NOT_FOUND" &&
        !!s.git_url &&
        canonicalizeGitUrl(s.git_url) === target
    )
    .sort((a, b) => {
      const ra = a.status === "READY" ? 0 : 1;
      const rb = b.status === "READY" ? 0 : 1;
      if (ra !== rb) return ra - rb;
      return (b.created_at ?? "").localeCompare(a.created_at ?? ""); // newest first
    });
}
