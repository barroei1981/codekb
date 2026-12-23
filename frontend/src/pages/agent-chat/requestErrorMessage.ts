import type { TFunction } from "i18next";
import { ApiError } from "../../api/client";

/** What the page says about a chat request that failed. */
export function requestErrorMessage(error: unknown, t: TFunction): string {
  if (error instanceof ApiError && error.isExpiredCredentials) {
    return t("agentChat.reconnectToken", { message: error.message });
  }
  // Other authz denials (hyperspace_access_denied, read_denied): the authz-aware
  // message names the blocked member spaces.
  if (error instanceof ApiError && error.isAuthz) return error.displayMessage;
  return (error as Error).message || t("agentChat.requestFailed");
}
