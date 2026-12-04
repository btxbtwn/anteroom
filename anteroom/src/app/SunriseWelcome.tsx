import { ArrowRightIcon, ChartColumnIcon, Rows3Icon, SettingsIcon, SquarePenIcon } from "lucide-react";
import type { CSSProperties } from "react";
import { AnteroomLogo, anteroomLogoPalette } from "../components/AnteroomLogo";
import { stopTitlebarDrag } from "../components/WorkspaceTopbar";
import { Panel } from "../components/WorkspacePage";
import { Button } from "../components/ui/button";
import "./sunriseWelcome.css";

const sunriseColors = {
  "--sunrise-sky": anteroomLogoPalette.sky,
  "--sunrise-violet": anteroomLogoPalette.violet,
  "--sunrise-orchid": anteroomLogoPalette.orchid,
  "--sunrise-coral": anteroomLogoPalette.coral,
  "--sunrise-amber": anteroomLogoPalette.amber,
  "--sunrise-cream": anteroomLogoPalette.cream,
} as CSSProperties;

type SunriseWelcomeProps = {
  name?: string;
  onInventory: () => void;
  onCreateDraft: () => void;
  onAnalytics: () => void;
  onSettings: () => void;
  onContinue: () => void;
};

export default function SunriseWelcome({
  name, onInventory, onCreateDraft, onAnalytics, onSettings, onContinue,
}: SunriseWelcomeProps) {
  const shortcuts = [
    { label: "Inventory", icon: Rows3Icon, action: onInventory },
    { label: "Create draft", icon: SquarePenIcon, action: onCreateDraft },
    { label: "Analytics", icon: ChartColumnIcon, action: onAnalytics },
    { label: "Settings", icon: SettingsIcon, action: onSettings },
  ];

  return (
    <main className="flex min-h-dvh flex-col bg-background text-foreground" data-sunrise-cursor="">
      <header className="sunrise-scene" style={sunriseColors}>
        <div aria-hidden="true">
          <div className="sunrise-sun"><span /><span /><span /><span /></div>
          <div className="sunrise-hills" />
          <div className="sunrise-water"><span /><span /><span /><span /><span /></div>
        </div>
        <div className="pywebview-drag-region relative flex items-center justify-between gap-4 px-5 py-4 sm:px-8 sm:py-6 [html.desktop-app_&]:pl-(--traffic-light-inset)">
          <div className="flex items-center gap-2 text-sm font-semibold">
            <AnteroomLogo className="size-8 shrink-0" />
            Anteroom
          </div>
          <Button variant="media-close" className="min-h-11 [-webkit-app-region:no-drag]" onMouseDown={stopTitlebarDrag} onClick={onContinue}>
            Continue to Today
            <ArrowRightIcon aria-hidden="true" />
          </Button>
        </div>
      </header>
      <section aria-labelledby="sunrise-greeting" className="mx-auto flex w-full max-w-4xl flex-1 flex-col justify-center gap-6 px-5 py-8 sm:px-6 sm:py-12">
        <h1 id="sunrise-greeting" className="wrap-anywhere text-xl font-semibold tracking-tight sm:text-center sm:text-2xl">
          What should we start with today{name ? `, ${name}` : ""}?
        </h1>
        <Panel
          role="group"
          aria-label="Workspace shortcuts"
          className="grid divide-y divide-border/60 md:grid-cols-4 md:divide-x md:divide-y-0"
          divided={false}
        >
          {shortcuts.map(({ label, icon: Icon, action }) => (
            <Button
              key={label}
              variant="ghost"
              className="min-h-12 w-full justify-start rounded-none px-4 md:min-h-16"
              onClick={() => {
                action();
                onContinue();
              }}
            >
              <Icon aria-hidden="true" />
              <span className="flex-1 text-left">{label}</span>
              <ArrowRightIcon aria-hidden="true" />
            </Button>
          ))}
        </Panel>
      </section>
    </main>
  );
}
