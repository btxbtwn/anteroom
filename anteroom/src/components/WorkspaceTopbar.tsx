import type { MouseEvent, ReactElement, ReactNode } from "react";
import { PanelLeftCloseIcon, PanelLeftIcon, PanelRightCloseIcon, PanelRightIcon } from "lucide-react";
import { AnteroomLogo } from "./AnteroomLogo";
import { Badge } from "./ui/badge";
import { Toggle } from "./ui/toggle";
import { Tooltip, TooltipPopup, TooltipTrigger } from "./ui/tooltip";
import type { WorkspaceCrumbs } from "./workspaceCrumbs";

/** A titlebar click must not start a window drag on the desktop build. */
export function stopTitlebarDrag(event: MouseEvent<HTMLElement>) {
  event.stopPropagation();
}

interface Props {
  crumbs: WorkspaceCrumbs;
  accountControls?: ReactNode;
  /** Marketplace work across items, beside the account controls. */
  activity?: ReactNode;
  /** Previous/next item navigation for the open listing. */
  navigation?: ReactNode;
  /** Listings sidebar is open. */
  sidebarOpen: boolean;
  onToggleSidebar: () => void;
  /** The view's right-hand panel (the listing inspector or the assistant's chats), `null` when it has none. */
  rightPanel: RightPanel | null;
}

export interface RightPanel {
  open: boolean;
  /** What the panel holds, as in "Hide the listing inspector". */
  name: string;
  /** The panel element's id. */
  controls: string;
  onToggle: () => void;
  /** Drawn in place of the panel icon, as the clock for the assistant's history. */
  icon?: ReactElement;
  /** The view's own buttons, before the toggle. */
  actions?: ReactNode;
}

/** A ghost panel toggle with a tooltip, as T3 Code's PanelLayoutControls. */
function PanelToggle({
  pressed,
  label,
  controls,
  onToggle,
  children,
}: {
  pressed: boolean;
  label: string;
  controls: string;
  onToggle: () => void;
  children: ReactElement;
}) {
  return (
    <Tooltip>
      <TooltipTrigger
        render={
          <Toggle
            className="shrink-0 [-webkit-app-region:no-drag]"
            pressed={pressed}
            onPressedChange={onToggle}
            aria-label={label}
            aria-expanded={pressed}
            aria-controls={controls}
            variant="ghost"
            size="sm"
            onMouseDown={stopTitlebarDrag}
          />
        }
      >
        {children}
      </TooltipTrigger>
      <TooltipPopup side="bottom">{label}</TooltipPopup>
    </Tooltip>
  );
}

/**
 * T3 Code's seamless titlebar: a transparent bar over the columns, which run to
 * the window's top edge in their own colours. With the listings sidebar open the
 * toggle sits over the sidebar and the crumbs start 20px into the main pane.
 */
export function WorkspaceTopbar({ crumbs, sidebarOpen, onToggleSidebar, rightPanel, accountControls, activity, navigation }: Props) {
  return (
    <header className="workspace-topbar absolute inset-x-0 top-0 z-2 flex h-(--workspace-topbar-height) items-center gap-2 pr-2.5 pl-(--topbar-inset) select-none [--topbar-inset:--spacing(3)] max-[900px]:hidden [html.desktop-app_&]:[--topbar-inset:var(--traffic-light-inset)]">
      {/* The pywebview window drags by this layer; controls sit above it. */}
      <div className="pywebview-drag-region absolute inset-0" aria-hidden="true" />
      <div
        className={
          sidebarOpen
            ? "relative flex w-[calc(var(--nav-rail-width)+var(--sidebar-column-width)-var(--topbar-inset))] shrink-0 items-center"
            : "relative flex shrink-0 items-center"
        }
      >
        <PanelToggle
          pressed={sidebarOpen}
          label={sidebarOpen ? "Hide listings" : "Show listings"}
          controls="listings-sidebar"
          onToggle={onToggleSidebar}
        >
          {sidebarOpen ? <PanelLeftCloseIcon className="size-4" /> : <PanelLeftIcon className="size-4" />}
        </PanelToggle>
        {sidebarOpen ? (
          <div className="ml-1.5 flex min-w-0 items-center gap-2 text-sm font-semibold tracking-tight text-foreground">
            <AnteroomLogo className="size-7 shrink-0" />
            <span className="truncate">Anteroom</span>
            <Badge variant="secondary" size="sm" className="font-normal text-muted-foreground">
              Beta
            </Badge>
          </div>
        ) : null}
      </div>
      <div
        className={`relative flex h-7 min-w-0 flex-1 items-center gap-2 text-sm leading-none tracking-tight${sidebarOpen ? " pl-3" : ""}`}
      >
        <span className="shrink-0 text-muted-foreground">{crumbs.context}</span>
        {crumbs.title ? (
          <>
            <span className="shrink-0 text-muted-foreground/60" aria-hidden="true">/</span>
            <span className="min-w-0 truncate font-medium text-foreground" title={crumbs.title}>
              {crumbs.title}
            </span>
          </>
        ) : null}
      </div>
      {navigation}
      {rightPanel === null ? null : (
        <div className="relative ml-auto flex min-w-0 items-center gap-1">
          {rightPanel.actions}
          <PanelToggle
            pressed={rightPanel.open}
            label={`${rightPanel.open ? "Hide" : "Show"} ${rightPanel.name}`}
            controls={rightPanel.controls}
            onToggle={rightPanel.onToggle}
          >
            {rightPanel.icon ?? (rightPanel.open ? <PanelRightCloseIcon className="size-4" /> : <PanelRightIcon className="size-4" />)}
          </PanelToggle>
        </div>
      )}
      {activity && <div className="relative flex shrink-0 items-center gap-1 [-webkit-app-region:no-drag]">{activity}</div>}
      {accountControls && <div className="relative flex shrink-0 items-center gap-2 [-webkit-app-region:no-drag]">{accountControls}</div>}
    </header>
  );
}
