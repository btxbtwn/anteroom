import { useState, type ReactNode } from "react";
import { ErrorBoundary } from "../components/ErrorBoundary";
import { PageActiveContext } from "./pageActive";

/**
 * Leaves a visited page mounted and hides it while another page is shown.
 * `display: none` takes it out of layout, painting, focus and the accessibility
 * tree, while keeping its charts, tabs, filters and state from rebuilding when
 * the seller returns (#2485). Descendants read `usePageActive` to pause their
 * queries and timers until the page is shown again.
 *
 * Each kept page owns its own error boundary so an error in a hidden page
 * cannot replace the visible one, and the boundary resets only when the seller
 * enters the page, never while it is hidden.
 */
export function KeptPage({ active, errorLabel, children }: {
  active: boolean;
  errorLabel: string;
  children: ReactNode;
}) {
  // Hold the last rendered element while hidden so unrelated parent renders
  // (inventory polls, other page state) do not re-render a hidden page. Never
  // mount the page off-screen before its first visit.
  const [shown, setShown] = useState<ReactNode>(() => (active ? children : null));
  // Count entries into the page so errors reset only when it becomes visible.
  const [wasActive, setWasActive] = useState(active);
  const [entry, setEntry] = useState(active ? 1 : 0);
  if (active !== wasActive) {
    setWasActive(active);
    if (active) setEntry((value) => value + 1);
  }
  if (active && shown !== children) setShown(children);
  return (
    <PageActiveContext.Provider value={active}>
      <div hidden={!active} className={active ? "contents" : undefined}>
        {shown === null ? null : (
          <ErrorBoundary label={errorLabel} resetKey={entry}>
            {shown}
          </ErrorBoundary>
        )}
      </div>
    </PageActiveContext.Provider>
  );
}
