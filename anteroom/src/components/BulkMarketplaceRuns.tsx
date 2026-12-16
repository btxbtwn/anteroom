import { dismissBulkMarketplaceRun, stopBulkMarketplaceRun, useBulkMarketplaceRuns } from "../bulkMarketplaceRuns";
import { outcomeText } from "../bulkMarketplace";
import { marketplaceName } from "./marketplaceNames";
import { Button } from "./ui/button";
import { Spinner } from "./ui/spinner";

const DONE: Record<string, string> = { list: "Listed", delist: "Delisted", relist: "Relisted", update: "Updated", not_listed: "Marked not listed" };
const ACTIVE: Record<string, string> = { list: "Listing", delist: "Delisting", relist: "Relisting", update: "Updating", not_listed: "Marking not listed" };
const VERB: Record<string, string> = { list: "List", delist: "Delist", relist: "Relist", update: "Update", not_listed: "Mark as not listed" };

function names(values: readonly string[]): string {
  return values.map(marketplaceName).join(", ");
}

/** Workspace tray for marketplace batches the seller started from the sidebar. */
export function BulkMarketplaceRuns() {
  const runs = useBulkMarketplaceRuns();
  if (!runs.length) return null;
  return <div className="fixed bottom-4 right-4 z-20 flex max-h-[60dvh] w-[min(28rem,calc(100vw-2rem))] flex-col gap-2 overflow-y-auto" role="region" aria-label="Marketplace action results">
    {runs.map((run) => {
      const action = run.tasks[0]?.request.action || "list";
      const done = run.tasks.filter((task) => task.state === "done").length;
      const attention = run.tasks.filter((task) => task.state === "failed" || task.state === "unconfirmed").length;
      const pending = run.tasks.filter((task) => task.state === "pending").length;
      const stopped = run.tasks.some((task) => task.state === "pending") && !run.running;
      const title = `${VERB[action] || "Marketplace action"} results`;
      return <section key={run.id} className="rounded-xl border border-border/60 bg-card p-3 text-sm" aria-label={title}>
        <div className="flex items-start gap-2">
          {run.running ? <Spinner size="xs" tone="muted" aria-hidden="true" role="presentation" aria-label={undefined} className="mt-1 shrink-0" /> : null}
          <div className="min-w-0 flex-1">
            <h2 className="font-medium">{title}</h2>
            <p role="status" className="text-muted-foreground text-xs tabular-nums" aria-live="polite">
              {done} done · {attention} need attention · {pending} not started
              {stopped ? " · stopped" : ""}
            </p>
          </div>
          {run.running ? <Button type="button" variant="outline" size="xs" disabled={run.stopRequested}
            onClick={() => stopBulkMarketplaceRun(run.id)}>{run.stopRequested ? "Stopping…" : "Stop"}</Button>
            : <Button type="button" variant="ghost" size="xs" onClick={() => dismissBulkMarketplaceRun(run.id)}>Dismiss</Button>}
        </div>
        <ul className="mt-2 space-y-2">
          {run.tasks.map((task) => {
            const active = run.activeIds.has(task.id);
            return <li key={task.id} className="min-w-0 space-y-1 rounded-lg border border-border/60 p-2">
              <p className="font-medium text-xs">{task.title}</p>
              {active ? <p className="text-xs">{ACTIVE[task.request.action]} on {names(task.request.marketplaces)}…</p>
                : task.state === "done" ? <>
                  <p className="text-xs">{DONE[task.request.action]} on {names(task.request.marketplaces)}</p>
                  {(task.outcomes || []).map((outcome) => <p key={outcome.marketplace} className="text-muted-foreground text-xs">{outcomeText(outcome, task.request.action)}</p>)}
                </> : task.state === "pending" ? <p className="text-muted-foreground text-xs">Not started</p>
                : <>
                  <p className="break-words text-xs text-destructive-foreground">{task.error}</p>
                  {(task.outcomes || []).filter((outcome) => !outcome.ok).map((outcome) => (
                    <p key={outcome.marketplace} className="break-words text-xs">{outcomeText(outcome, task.request.action)}</p>
                  ))}
                </>}
            </li>;
          })}
        </ul>
      </section>;
    })}
  </div>;
}
