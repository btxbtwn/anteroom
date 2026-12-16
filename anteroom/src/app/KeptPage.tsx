import { useState, type ReactNode } from "react";

/**
 * Leaves a visited page mounted and hides it while another page is shown.
 * `display: none` takes it out of layout, painting, focus and the accessibility
 * tree, while keeping its charts, tabs, filters and state from rebuilding when
 * the seller returns (#2485).
 */
export function KeptPage({ active, children }: { active: boolean; children: ReactNode }) {
  // Hold the last rendered element while hidden so unrelated parent renders
  // (inventory polls, other page state) do not re-render a hidden page.
  const [shown, setShown] = useState(children);
  if (active && shown !== children) setShown(children);
  return (
    <div hidden={!active} className={active ? "contents" : undefined}>
      {shown}
    </div>
  );
}
