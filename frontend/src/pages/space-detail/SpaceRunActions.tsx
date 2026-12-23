import { useEffect, useState } from "react";
import { useTranslation } from "react-i18next";
import type { TFunction } from "i18next";
import Alert from "@cloudscape-design/components/alert";
import Box from "@cloudscape-design/components/box";
import Button from "@cloudscape-design/components/button";
import Modal from "@cloudscape-design/components/modal";
import SpaceBetween from "@cloudscape-design/components/space-between";
import { api, ApiError, type AnalysisStatus, type SpaceLockView } from "../../api/client";
import { fmtWhenShort } from "./format";

export type ShowFlash = (type: "error" | "info", message: string) => void;

const STOPPABLE_OPERATIONS = ["analysis", "upload_analysis", "refresh"];

const operationLabel = (t: TFunction, operation: string) =>
  t(`spaceLock.operation.${operation}`, { defaultValue: operation });

/** Why a change action is unavailable; undefined while nothing holds the space. */
export const lockedReason = (t: TFunction, lock: SpaceLockView | null | undefined) =>
  lock ? t("spaceLock.disabledReason", { operation: operationLabel(t, lock.operation) }) : undefined;

/** The message of a change request refused because an operation holds the space. */
export const busyMessage = (t: TFunction, error: unknown) =>
  error instanceof ApiError && error.reason === "space_busy"
    ? t("spaceLock.disabledReason", { operation: operationLabel(t, error.operation ?? "") })
    : undefined;

/** Names the operation holding the space, stops a running one, and says when a refresh was stopped. */
export default function SpaceRunActions({
  spaceId,
  status,
  loadStatus,
  showFlash,
}: {
  spaceId: string;
  status: AnalysisStatus | null;
  loadStatus: () => Promise<unknown>;
  showFlash: ShowFlash;
}) {
  const { t } = useTranslation();
  const [confirmVisible, setConfirmVisible] = useState(false);
  const [stopping, setStopping] = useState(false);
  const lock = status?.lock;

  useEffect(() => {
    if (!lock) setStopping(false);
  }, [lock]);

  if (!lock) {
    return status?.status === "STOPPED" ? (
      <Alert type="info" header={t("spaceRun.stopped")}>{t("spaceRun.stoppedBody")}</Alert>
    ) : null;
  }

  // A server without can_change still refuses the stop of a read-only user.
  const canStop = STOPPABLE_OPERATIONS.includes(lock.operation) && status?.can_change !== false;

  const stopRun = async () => {
    setConfirmVisible(false);
    setStopping(true);
    try {
      const outcome = await api.stopRun(spaceId);
      if (!outcome.stopping) {
        setStopping(false);
        showFlash("info", t("spaceRun.nothingToStop"));
      }
      await loadStatus();
    } catch (e: any) {
      setStopping(false);
      showFlash(
        "error",
        e instanceof ApiError && e.isAuthz ? e.displayMessage : t("spaceRun.errStopFailed", { message: e.message }),
      );
    }
  };

  return (
    <>
      <Alert
        type="info"
        header={t("spaceLock.busyHeader")}
        action={
          canStop ? (
            <Button disabled={stopping} onClick={() => setConfirmVisible(true)}>
              {stopping ? t("spaceRun.stopping") : t("spaceRun.stop")}
            </Button>
          ) : undefined
        }
      >
        {t("spaceLock.busyBody", { operation: operationLabel(t, lock.operation), since: fmtWhenShort(lock.since) ?? lock.since })}
      </Alert>
      <Modal
        visible={confirmVisible}
        onDismiss={() => setConfirmVisible(false)}
        header={t("spaceRun.stopConfirmHeader")}
        footer={
          <Box float="right">
            <SpaceBetween direction="horizontal" size="xs">
              <Button onClick={() => setConfirmVisible(false)}>{t("common.cancel")}</Button>
              <Button variant="primary" onClick={stopRun}>{t("spaceRun.stopConfirm")}</Button>
            </SpaceBetween>
          </Box>
        }
      >
        {t("spaceRun.stopConfirmBody")}
      </Modal>
    </>
  );
}
