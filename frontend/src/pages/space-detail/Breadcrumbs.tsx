import { useNavigate } from "react-router-dom";
import { useTranslation } from "react-i18next";
import BreadcrumbGroup from "@cloudscape-design/components/breadcrumb-group";

export function Breadcrumbs({ spaceId, navigate }: { spaceId: string; navigate: ReturnType<typeof useNavigate> }) {
  const { t } = useTranslation();
  return (
    <BreadcrumbGroup items={[
      { text: t("common.breadcrumbRoot"), href: "/" },
      { text: t("nav.spaces"), href: "/" },
      { text: spaceId, href: `/spaces/${spaceId}` },
    ]} onFollow={(e) => { e.preventDefault(); navigate(e.detail.href); }} />
  );
}
