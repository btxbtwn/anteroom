import { useWorkspaceRuntime } from "../app/runtime";
import { useEffect, useRef } from "react";
import type { ImportMarketplace } from "../api/inventoryImport";
import {
  DEFAULT_SETTINGS_SECTION,
  settingsSectionFor,
  type SettingsSectionId,
} from "./settingsNav";
import { AgentSettings } from "./settings/AgentSettings";
import { AssistantSettings } from "./settings/AssistantSettings";
import { ConnectionsSettings } from "./settings/ConnectionsSettings";
import { MarketplaceImportScreen, importButtonId } from "./settings/MarketplaceImport";
import { DataSettings } from "./settings/DataSettings";
import { ExperimentalSettings } from "./settings/ExperimentalSettings";
import { GeneralSettings } from "./settings/GeneralSettings";
import { HelpSettings } from "./settings/HelpSettings";
import { ListingsSettings } from "./settings/ListingsSettings";
import { LogsSettings } from "./settings/LogsSettings";
import { NotificationsSettings } from "./settings/NotificationsSettings";
import { PlanSettings } from "./settings/PlanSettings";
import { ProvidersSettings } from "./settings/ProvidersSettings";
import { UsageSettings } from "./settings/UsageSettings";
import { SettingsPageContainer } from "./settings/SettingsLayout";

function scrollToSettingsTarget(targetId: string) {
  const target = document.getElementById(targetId);
  if (!target) return false;
  // A row behind a closed disclosure (Settings → Connections → Advanced) opens it first.
  for (let details = target.closest("details"); details; details = details.parentElement?.closest("details") ?? null) {
    details.open = true;
  }
  const prefersReducedMotion = window.matchMedia("(prefers-reduced-motion: reduce)").matches;
  target.scrollIntoView({
    behavior: prefersReducedMotion ? "auto" : "smooth",
    block: "center",
  });
  target.focus({ preventScroll: true });
  target.classList.remove("settings-search-target-pulse");
  if (!prefersReducedMotion) {
    void target.offsetWidth;
    target.classList.add("settings-search-target-pulse");
    target.addEventListener("blur", () => target.classList.remove("settings-search-target-pulse"), { once: true });
  }
  return true;
}

export function SettingsPage({
  section = DEFAULT_SETTINGS_SECTION,
  targetId = null,
  onTargetHandled,
  onOpenSetupGuide,
  onShowGettingStarted,
  onOpenListing,
  importMarketplace = null,
  onOpenImport,
  onCloseImport,
}: {
  onOpenListing: (id: string) => void;
  section?: SettingsSectionId;
  targetId?: string | null;
  onTargetHandled?: () => void;
  onOpenSetupGuide?: () => void;
  onShowGettingStarted?: () => void;
  /** Connections → Import from this marketplace, shown full width in place of Connections. */
  importMarketplace?: ImportMarketplace | null;
  onOpenImport?: (marketplace: ImportMarketplace) => void;
  onCloseImport?: () => void;
}) {
  const { hosted, features } = useWorkspaceRuntime();
  section = settingsSectionFor(section, hosted, features.has("managed_ai"));
  const importing = section === "connections" && importMarketplace ? importMarketplace : null;
  useEffect(() => {
    if (!targetId) return;
    const frame = window.requestAnimationFrame(() => {
      if (scrollToSettingsTarget(targetId)) onTargetHandled?.();
    });
    return () => window.cancelAnimationFrame(frame);
  }, [section, targetId, onTargetHandled]);
  // An Import screen opens at its top; leaving it puts focus back on the Import button that opened it.
  const lastImport = useRef<ImportMarketplace | null>(importing);
  useEffect(() => {
    const previous = lastImport.current;
    lastImport.current = importing;
    if (importing) {
      document.querySelector("[data-settings-page-scroll]")?.scrollTo({ top: 0 });
      return;
    }
    if (!previous || section !== "connections" || targetId) return;
    const frame = window.requestAnimationFrame(() => {
      const button = document.getElementById(importButtonId(previous));
      if (!button) return;
      button.scrollIntoView({ block: "center" });
      button.focus({ preventScroll: true });
    });
    return () => window.cancelAnimationFrame(frame);
  }, [importing, section, targetId]);

  return (
    <SettingsPageContainer className={section === "providers" ? "@container/providers" : undefined}>
      <h1 className="sr-only">Settings</h1>
      {section === "general" ? <GeneralSettings onOpenSetupGuide={onOpenSetupGuide} onShowGettingStarted={onShowGettingStarted} /> : null}
      {section === "usage" ? (
        <>
          <PlanSettings />
          <UsageSettings />
        </>
      ) : null}
      {section === "listings" ? <ListingsSettings onOpenListing={onOpenListing} /> : null}
      {section === "assistant" ? <AssistantSettings /> : null}
      {section === "providers" ? <ProvidersSettings /> : null}
      {importing ? (
        <MarketplaceImportScreen marketplace={importing} onBack={() => onCloseImport?.()} onOpenListing={onOpenListing} />
      ) : section === "connections" ? <ConnectionsSettings onOpenImport={onOpenImport} /> : null}
      {section === "notifications" ? <NotificationsSettings hosted={hosted} /> : null}
      {section === "agents" ? <AgentSettings /> : null}
      {section === "data" ? <DataSettings /> : null}
      {section === "logs" ? <LogsSettings /> : null}
      {section === "experimental" ? <ExperimentalSettings /> : null}
      {section === "help" ? <HelpSettings /> : null}
    </SettingsPageContainer>
  );
}
