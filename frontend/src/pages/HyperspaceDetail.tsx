import { useState } from "react";
import { useParams, useNavigate } from "react-router-dom";
import { useTranslation } from "react-i18next";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import Container from "@cloudscape-design/components/container";
import Header from "@cloudscape-design/components/header";
import SpaceBetween from "@cloudscape-design/components/space-between";
import Box from "@cloudscape-design/components/box";
import Button from "@cloudscape-design/components/button";
import BreadcrumbGroup from "@cloudscape-design/components/breadcrumb-group";
import Flashbar, { FlashbarProps } from "@cloudscape-design/components/flashbar";
import Modal from "@cloudscape-design/components/modal";
import Spinner from "@cloudscape-design/components/spinner";
import Alert from "@cloudscape-design/components/alert";
import KeyValuePairs from "@cloudscape-design/components/key-value-pairs";
import Tabs from "@cloudscape-design/components/tabs";
import { api } from "../api/client";
import OverviewPanel from "./hyperspace-detail/OverviewPanel";
import MembersPanel from "./hyperspace-detail/MembersPanel";
import { MIN_SPACES, useMemberEditing } from "./hyperspace-detail/useMemberEditing";
import { useHyperspaceOverview } from "./hyperspace-detail/useHyperspaceOverview";

export default function HyperspaceDetail() {
  const { t } = useTranslation();
  const { hyperspaceId } = useParams<{ hyperspaceId: string }>();
  const navigate = useNavigate();
  const queryClient = useQueryClient();

  const {
    data: hyperspace,
    isLoading: hsLoading,
    isError: hsError,
    error: hsErrorObj,
  } = useQuery({
    queryKey: ["hyperspace", hyperspaceId],
    queryFn: () => api.getHyperspace(hyperspaceId!),
    enabled: !!hyperspaceId,
  });

  const { data: spaces = [] } = useQuery({
    queryKey: ["spaces"],
    queryFn: () => api.listSpaces(),
  });

  const [flash, setFlash] = useState<FlashbarProps.MessageDefinition[]>([]);
  const [deleteVisible, setDeleteVisible] = useState(false);
  const [deleting, setDeleting] = useState(false);

  const [activeTabId, setActiveTabId] = useState("overview");

  const showError = (msg: string) =>
    setFlash([{ type: "error", content: msg, dismissible: true, onDismiss: () => setFlash([]) }]);

  const memberEditing = useMemberEditing(hyperspaceId, hyperspace, spaces, setFlash, showError);

  const overview = useHyperspaceOverview(hyperspaceId, hyperspace, showError);
  const {
    overviewDocDefs,
    overviewSubmitting,
    overviewConfirmVisible,
    setOverviewConfirmVisible,
    isStale,
    generateOverview,
  } = overview;

  const handleDelete = async () => {
    if (!hyperspaceId) return;
    setDeleting(true);
    try {
      await api.deleteHyperspace(hyperspaceId);
      queryClient.invalidateQueries({ queryKey: ["hyperspaces"] });
      navigate("/hyperspaces");
    } catch (e: any) {
      showError(t("hyperspaceDetail.deleteFailed", { message: e.message }));
      setDeleting(false);
    }
  };

  const breadcrumbs = (
    <BreadcrumbGroup
      items={[
        { text: t("common.breadcrumbRoot"), href: "/" },
        { text: t("nav.hyperspaces"), href: "/hyperspaces" },
        { text: hyperspace?.name ?? hyperspaceId ?? "", href: `/hyperspaces/${hyperspaceId}` },
      ]}
      onFollow={(e) => {
        e.preventDefault();
        navigate(e.detail.href);
      }}
    />
  );

  if (hsLoading) {
    return (
      <SpaceBetween size="l">
        {breadcrumbs}
        <Box textAlign="center" padding="xxl">
          <Spinner size="large" />
        </Box>
      </SpaceBetween>
    );
  }

  if (hsError || !hyperspace) {
    return (
      <SpaceBetween size="l">
        {breadcrumbs}
        <Box textAlign="center" padding="xxl">
          <b>{t("hyperspaceDetail.notFoundTitle")}</b>
          <Box variant="p" color="text-body-secondary" padding={{ top: "xs" }}>
            {(hsErrorObj as Error)?.message || t("hyperspaceDetail.notFoundDefault")}
          </Box>
          <Box padding={{ top: "s" }}>
            <Button onClick={() => navigate("/hyperspaces")}>{t("hyperspaceDetail.backToHyperspaces")}</Button>
          </Box>
        </Box>
      </SpaceBetween>
    );
  }

  const inaccessibleIds = hyperspace.inaccessible_space_ids ?? [];
  const inaccessible = new Set(inaccessibleIds);

  return (
    <SpaceBetween size="l">
      {breadcrumbs}
      <Flashbar items={flash} />

      <Header
        variant="h1"
        actions={
          <SpaceBetween direction="horizontal" size="xs">
            <Button onClick={() => navigate("/hyperspaces")}>{t("hyperspaceDetail.backToHyperspaces")}</Button>
            <Button onClick={() => setDeleteVisible(true)}>{t("hyperspaceDetail.delete")}</Button>
          </SpaceBetween>
        }
      >
        {hyperspace.name}
      </Header>

      {hyperspace.invalid && (
        <Alert type="warning" header={t("hyperspaceDetail.invalidHeader")}>
          {t("hyperspaceDetail.invalidBodyPrefix")}<b>{t("common.statusDeleted")}</b>{t("hyperspaceDetail.invalidBodySuffix", { min: MIN_SPACES })}
        </Alert>
      )}

      {inaccessibleIds.length > 0 && (
        <Alert type="warning" header={t("hyperspaceDetail.noAccessHeader")}>
          {t("hyperspaceDetail.noAccessBody", { count: inaccessibleIds.length, ids: inaccessibleIds.join(", ") })}
        </Alert>
      )}

      <Container header={<Header variant="h2">{t("hyperspaceDetail.detailsHeader")}</Header>}>
        <SpaceBetween size="l">
          <KeyValuePairs
            columns={3}
            items={[
              { label: t("hyperspaceDetail.detailName"), value: hyperspace.name },
              { label: t("hyperspaceDetail.detailId"), value: <Box variant="code">{hyperspace.hyperspace_id}</Box> },
              { label: t("hyperspaceDetail.detailCreatedBy"), value: hyperspace.created_by || "—" },
              {
                label: t("hyperspaceDetail.detailUpdated"),
                value: hyperspace.updated_at
                  ? new Date(hyperspace.updated_at).toLocaleString(undefined, {
                      year: "numeric",
                      month: "short",
                      day: "2-digit",
                      hour: "2-digit",
                      minute: "2-digit",
                    })
                  : "—",
              },
            ]}
          />
        </SpaceBetween>
      </Container>

      <Tabs
        activeTabId={activeTabId}
        onChange={({ detail }) => setActiveTabId(detail.activeTabId)}
        tabs={[
          {
            label: t("hyperspaceDetail.tabOverview"),
            id: "overview",
            content: <OverviewPanel hyperspace={hyperspace} overview={overview} />,
          },
          {
            label: t("hyperspaceDetail.tabMembers"),
            id: "members",
            content: <MembersPanel editing={memberEditing} inaccessible={inaccessible} />,
          },
        ]}
      />

      <Modal
        visible={deleteVisible}
        onDismiss={() => setDeleteVisible(false)}
        header={t("hyperspaceDetail.deleteHeader")}
        footer={
          <Box float="right">
            <SpaceBetween direction="horizontal" size="xs">
              <Button onClick={() => setDeleteVisible(false)}>{t("common.cancel")}</Button>
              <Button variant="primary" loading={deleting} onClick={handleDelete}>
                {t("hyperspaceDetail.delete")}
              </Button>
            </SpaceBetween>
          </Box>
        }
      >
        {t("hyperspaceDetail.deleteBodyPrefix")}<Box variant="code">{hyperspace.name}</Box>{t("hyperspaceDetail.deleteBodySuffix")}
      </Modal>

      {/* Hyperspace overview generation confirmation (cost/time warning) */}
      <Modal
        visible={overviewConfirmVisible}
        onDismiss={() => setOverviewConfirmVisible(false)}
        header={t("hyperspaceDetail.confirmHeader")}
        footer={
          <Box float="right">
            <SpaceBetween direction="horizontal" size="xs">
              <Button onClick={() => setOverviewConfirmVisible(false)}>{t("common.cancel")}</Button>
              <Button
                variant="primary"
                iconName="gen-ai"
                loading={overviewSubmitting}
                onClick={generateOverview}
              >
                {t("hyperspaceDetail.generate")}
              </Button>
            </SpaceBetween>
          </Box>
        }
      >
        {overviewDocDefs.length > 0 && !isStale ? (
          <SpaceBetween size="m">
            <Box variant="p">
              {t("hyperspaceDetail.confirmUpToDate")}
            </Box>
          </SpaceBetween>
        ) : (
          <SpaceBetween size="m">
            <Box variant="p">
              {t("hyperspaceDetail.confirmBodyPrefix")}<b>{hyperspace.space_ids.length}</b>{t("hyperspaceDetail.confirmBodySuffix", { count: hyperspace.space_ids.length })}
            </Box>
            <Alert type="warning">
              {t("hyperspaceDetail.confirmWarning")}
            </Alert>
          </SpaceBetween>
        )}
      </Modal>
    </SpaceBetween>
  );
}
