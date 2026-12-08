import { useState } from "react";
import { useQuery, useMutation, useQueryClient } from "@tanstack/react-query";
import { api, type SellerCountry } from "../../api/client";
import { settingsUiQuery } from "../../api/pageQueries";
import type { ListingNames } from "../../api/types";
import { frontendBuildState } from "../buildStamp";
import { useStudioUpdate } from "../UpdateButton";
import { ChangelogDialog } from "../ChangelogDialog";
import { PreviousVersionsDialog } from "../PreviousVersionsDialog";
import { applyTheme, normalizeTheme, type ThemePreference } from "../../theme";
import { Button } from "../ui/button";
import { Spinner } from "../ui/spinner";
import { SettingsCode, SettingsNote, SettingsRow, SettingsSection, SettingsSelect } from "./SettingsLayout";
import { useWorkspaceRuntime } from "../../app/runtime";
import { reopenGettingStarted } from "../../onboarding";
import { ErrorEmailStatus } from "./ErrorEmailStatus";

function AppearanceSection() {
  const queryClient = useQueryClient();
  const { data, isPending } = useQuery(settingsUiQuery);
  const mutation = useMutation({
    mutationFn: (theme: ThemePreference) => api.settings.setUi({ theme }),
    onSuccess: (payload) => {
      queryClient.setQueryData(["settings-ui"], payload);
      applyTheme(normalizeTheme(payload.theme));
    },
  });
  const namesMutation = useMutation({
    mutationFn: (listingNames: ListingNames) => api.settings.setUi({ listing_names: listingNames }),
    onSuccess: (payload) => queryClient.setQueryData(["settings-ui"], payload),
  });
  const theme = normalizeTheme(data?.theme);

  return (
    <SettingsSection id="appearance" title="Appearance">
      <SettingsRow
        title="Theme"
        description="System follows your device’s light or dark setting."
        control={
          <SettingsSelect<ThemePreference>
            aria-label="Theme"
            value={theme}
            disabled={isPending || mutation.isPending}
            onChange={(value) => mutation.mutate(value)}
            options={[
              { value: "system", label: "System" },
              { value: "light", label: "Light" },
              { value: "dark", label: "Dark" },
            ]}
          />
        }
      />
      <SettingsRow
        id="listing-names"
        title="Listing names"
        description="What the sidebar calls each listing; one without a SKU keeps its title."
        control={
          <SettingsSelect<ListingNames>
            aria-label="Listing names"
            value={data?.listing_names ?? "title"}
            disabled={isPending || namesMutation.isPending}
            onChange={(value) => namesMutation.mutate(value)}
            options={[
              { value: "title", label: "Title" },
              { value: "sku", label: "SKU" },
            ]}
          />
        }
      />
      {mutation.error || namesMutation.error ? (
        <SettingsNote tone="error">{mutation.error?.message || namesMutation.error?.message}</SettingsNote>
      ) : null}
    </SettingsSection>
  );
}

function DesktopAboutVersionRow({ version }: { version: string }) {
  const { available, busy, downloaded, description, iconTooltip, onClick, settingsLabel } = useStudioUpdate();
  const build = frontendBuildState(__STUDIO_BUILD__, version === "…" ? null : version);
  return (
    <SettingsRow
      title={
        <>
          Version
          <SettingsCode>{build.outdated ? build.label : version}</SettingsCode>
        </>
      }
      description={build.outdated ? build.title : description}
      control={
        <Button
          size="xs"
          variant={busy || available || downloaded ? "default" : "outline"}
          onClick={onClick}
          disabled={busy}
          aria-busy={busy || undefined}
          title={iconTooltip}
        >
          {busy ? <Spinner size="xs" /> : null}
          {settingsLabel}
        </Button>
      }
    />
  );
}

function AboutVersionRow({ version }: { version: string }) {
  const { hosted } = useWorkspaceRuntime();
  if (!hosted) return <DesktopAboutVersionRow version={version} />;
  const build = frontendBuildState(__STUDIO_BUILD__, version === "…" ? null : version);
  return (
    <SettingsRow
      title={<>Version<SettingsCode>{build.outdated ? build.label : version}</SettingsCode></>}
      description={build.outdated
        ? `This tab is running ${build.version}. The web app is on ${version}; reload to use that version.`
        : "Web updates are installed on the server. Reload this tab to load the current version."}
      control={<Button size="xs" variant="outline" onClick={() => window.location.reload()}>Reload app</Button>}
    />
  );
}

function WhatsNewRow() {
  const [open, setOpen] = useState(false);
  return (
    <>
      <SettingsRow
        title="What's new"
        description="Every change to Anteroom, newest first."
        control={
          <Button size="xs" variant="outline" onClick={() => setOpen(true)}>
            View changelog
          </Button>
        }
      />
      <ChangelogDialog open={open} onClose={() => setOpen(false)} />
    </>
  );
}

function PreviousVersionsRow() {
  const [open, setOpen] = useState(false);
  return (
    <>
      <SettingsRow
        title="Previous versions"
        description="Go back to an earlier build if the current one isn't working."
        control={
          <Button size="xs" variant="outline" onClick={() => setOpen(true)}>
            Choose version
          </Button>
        }
      />
      <PreviousVersionsDialog open={open} onClose={() => setOpen(false)} />
    </>
  );
}

function SellerRegionSection() {
  const client = useQueryClient();
  const region = useQuery({ queryKey: ["seller-region"], queryFn: api.settings.sellerRegion });
  const save = useMutation({
    mutationFn: api.settings.setSellerRegion,
    onSuccess: (value) => {
      client.setQueryData(["seller-region"], value);
      void client.invalidateQueries({ queryKey: ["settings-marketplaces"] });
      void client.invalidateQueries({ queryKey: ["native-editor-form"] });
      void client.invalidateQueries({ queryKey: ["marketplace-sessions"] });
    },
  });
  return (
    <SettingsSection id="seller-region" title="Seller region">
      <SettingsRow title="Country" description={region.data ? `Listing currency ${region.data.currency}` : undefined}
        control={<SettingsSelect<SellerCountry> aria-label="Seller country" value={region.data?.country ?? "US"}
          disabled={!region.data || save.isPending} onChange={(country) => save.mutate(country)}
          options={[
            { value: "US", label: "United States" }, { value: "CA", label: "Canada" },
            { value: "GB", label: "United Kingdom" }, { value: "AU", label: "Australia" },
          ]} />} />
      {(region.error || save.error) && <SettingsNote tone="error">{(region.error || save.error)?.message}</SettingsNote>}
    </SettingsSection>
  );
}

export function GeneralSettings({
  onOpenSetupGuide,
  onShowGettingStarted,
}: {
  onOpenSetupGuide?: () => void;
  onShowGettingStarted?: () => void;
}) {
  const { hosted } = useWorkspaceRuntime();
  const { data: status } = useQuery({
    queryKey: ["status"],
    queryFn: ({ signal }) => api.status({ signal }),
  });
  return (
    <>
      <AppearanceSection />
      <SellerRegionSection />
      <ErrorEmailStatus />
      <SettingsSection id="setup-guide" title="Getting started">
        <SettingsRow
          title="Getting started checklist"
          description="Show the Getting started checklist on Today to finish setting up AI, marketplaces, or your first listings."
          control={
            <Button
              size="xs"
              variant="outline"
              onClick={() => {
                reopenGettingStarted();
                onShowGettingStarted?.();
              }}
            >
              Show on Today
            </Button>
          }
        />
        {!hosted ? (
          <SettingsRow
            title="First-run tutorial"
            description="Walk through listing AI, marketplaces, Anteroom Bridge, and how the listing workspace is laid out."
            control={
              <Button size="xs" variant="outline" onClick={onOpenSetupGuide}>
                Open setup guide
              </Button>
            }
          />
        ) : null}
      </SettingsSection>
      <SettingsSection id="about" title="About">
        <AboutVersionRow version={status?.version || "…"} />
        <WhatsNewRow />
        {!hosted ? <PreviousVersionsRow /> : null}
      </SettingsSection>
    </>
  );
}
