import { useEffect, useRef, useState } from "react";
import { keepPreviousData, useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api } from "../api/client";
import type { ImportMarketplace, ImportReview, MarketplaceImportResult } from "../api/inventoryImport";
import { clearImportAll, importerFor, startImportAll, stopImportAll, useImportAll, type ImportAllRun } from "../importAll";
import { marketplaceName } from "./marketplaceNames";
import { PageError, PageNote, PageSection } from "./WorkspacePage";
import { Button } from "./ui/button";
import "./workspaceControls.css";
import { Checkbox } from "./ui/checkbox";
import { Input } from "./ui/input";

const SUPPORT: Record<ImportMarketplace, string> = {
  ebay: "Supports active US fixed-price listings in USD without variations.",
  etsy: "Supports active physical Etsy listings in USD without variations.",
  poshmark: "Reads your Poshmark closet through Chrome while you are signed in. Supports available listings in USD with one size.",
  mercari: "Reads your Mercari listings through Chrome while you are signed in. Supports items on sale in USD.",
  depop: "Reads your Depop shop through Chrome while you are signed in. Supports items for sale in USD with one size.",
};

interface ImportRequest { id: string; link?: string }

/** 44px on phones, where these sit close together. */
const TOUCH = "pointer-coarse:h-11";

export function InventoryImport({ marketplace, accountKey, onOpenListing }: { marketplace: ImportMarketplace; accountKey: string; onOpenListing: (id: string) => void }) {
  const queryClient = useQueryClient();
  const name = marketplaceName(marketplace);
  const direct = marketplace === "ebay" || marketplace === "etsy";
  const importer = importerFor(marketplace);
  const allKey = `${marketplace}:${accountKey}`;
  const all = useImportAll(allKey);
  const allBusy = all?.status === "running" || all?.status === "stopping";
  // A run for an account that is no longer the connected one stops here.
  useEffect(() => clearImportAll(marketplace, allKey), [marketplace, allKey]);
  const idPattern = marketplace === "ebay" ? "[0-9]{9,15}" : marketplace === "etsy" ? "[1-9][0-9]{0,19}" : undefined;
  const [page, setPage] = useState(1);
  // Chrome marketplaces page with their own cursor; cursors[n] opens page n + 1.
  const [cursors, setCursors] = useState<(string | null)[]>([null]);
  const cursor = cursors[page - 1] ?? null;
  const [selected, setSelected] = useState<string[]>([]);
  const [itemId, setItemId] = useState("");
  const validId = idPattern ? new RegExp(`^${idPattern}$`).test(itemId.trim()) : itemId.trim().length > 0;
  const [results, setResults] = useState<Record<string, MarketplaceImportResult>>({});
  const [errors, setErrors] = useState<Record<string, string>>({});
  const stop = useRef(false);
  const [stopping, setStopping] = useState(false);
  // Listings an import held because they look like an item already here. The server keeps them,
  // so they are still listed after a reload, on another device, and for the seller's assistant.
  const reviews = useQuery({ queryKey: ["import-reviews", marketplace], queryFn: () => api.importReviews.list(marketplace) });
  const candidates = useQuery({
    queryKey: direct ? ["inventory-import", marketplace, accountKey, page] : ["inventory-import", marketplace, accountKey, page, cursor],
    queryFn: () => importer.candidates(page, cursor),
    placeholderData: keepPreviousData,
    retry: false,
  });
  const refreshInventory = () => {
    void queryClient.invalidateQueries({ queryKey: ["conversations"] });
    void queryClient.invalidateQueries({ queryKey: ["inventory-import", marketplace] });
    void queryClient.invalidateQueries({ queryKey: ["import-reviews", marketplace] });
    void queryClient.invalidateQueries({ queryKey: ["marketplace-sales"] });
  };
  const held = all?.held ?? 0;
  useEffect(() => {
    if (held) void queryClient.invalidateQueries({ queryKey: ["import-reviews", marketplace] });
  }, [held, marketplace, queryClient]);
  const notAMatch = useMutation({
    mutationFn: (id: string) => api.importReviews.notAMatch(id),
    retry: false,
    onSettled: () => void queryClient.invalidateQueries({ queryKey: ["import-reviews", marketplace] }),
  });
  const run = useMutation({
    mutationFn: async (requests: ImportRequest[]) => {
      stop.current = false;
      setStopping(false);
      for (const { id, link } of requests) {
        if (stop.current) break;
        setErrors((previous) => { const next = { ...previous }; delete next[id]; return next; });
        try {
          const result = link ? await importer.importListing(id, link) : await importer.importListing(id);
          setResults((previous) => ({ ...previous, [id]: result }));
          setSelected((previous) => previous.filter((value) => value !== id));
        } catch (error) {
          setErrors((previous) => ({ ...previous, [id]: error instanceof Error ? error.message : "This listing could not be imported." }));
        }
      }
    },
    retry: false,
    onSettled: () => {
      setStopping(false);
      refreshInventory();
    },
  });
  const goTo = (next: number) => {
    if (next > page && candidates.data?.next_cursor) {
      const known = cursors.slice(0, page);
      known[page] = candidates.data.next_cursor;
      setCursors(known);
    }
    setPage(next);
    setSelected([]);
  };
  const rows = candidates.data?.rows ?? [];
  // A row that looks like an existing item waits for the seller to link it or import it on purpose.
  const available = rows.filter((row) => !row.reason && !row.conversation_id && !row.match && !results[row.id]).map((row) => row.id);
  const imported = Object.values(results);
  // Every suggested match on this page, one listing per local item: two listings
  // that look like the same item wait for the seller to pick.
  const suggested = rows.filter((row) => row.match && !row.conversation_id && !results[row.id]);
  const linkable = suggested.filter((row) => suggested.filter((other) => other.match!.conversation_id === row.match!.conversation_id).length === 1)
    .map((row) => ({ id: row.id, link: row.match!.conversation_id }));

  return <PageSection title={`Import from ${name}`} description={`Bring your active ${name} listings and photos into Anteroom. This reads ${name} and saves local inventory; it does not change or publish listings.`}>
    <PageNote>{SUPPORT[marketplace]} Existing Anteroom items are opened again without replacing their edits or photos. Linking a match only records that the item is live on {name}; check the suggested matches before linking them.</PageNote>
    <ImportAll name={name} run={all} busy={allBusy} disabled={run.isPending}
      onStart={() => startImportAll(allKey, marketplace, importer, refreshInventory, direct ? accountKey : undefined)} onStop={() => stopImportAll(allKey)}
      reviews={reviews.data?.reviews ?? []} reviewing={run.isPending || notAMatch.isPending} results={results} onOpenListing={onOpenListing}
      onImport={(id, link) => run.mutate([link ? { id, link } : { id }])} onNotAMatch={(id) => notAMatch.mutate(id)} />
    {notAMatch.error ? <PageError message={notAMatch.error.message} /> : null}
    <form className="inline-form" onSubmit={(event) => { event.preventDefault(); if (!run.isPending) run.mutate([{ id: itemId.trim() }]); }}>
      <label className="min-w-48 flex-1 space-y-1 text-xs">{direct ? `${name} listing ID` : `${name} listing link or ID`}
        {direct ? <Input required inputMode="numeric" pattern={idPattern} maxLength={marketplace === "ebay" ? 15 : 20} value={itemId} disabled={run.isPending}
          onChange={(event) => setItemId(event.target.value)} placeholder="123456789012" />
          : <Input required maxLength={2048} value={itemId} disabled={run.isPending}
            onChange={(event) => setItemId(event.target.value)} placeholder={`Paste the ${name} listing link`} />}
      </label>
      <Button className={TOUCH} type="submit" size="sm" variant="outline" disabled={run.isPending || allBusy || !validId}>Import listing</Button>
    </form>
    {candidates.error ? <PageError message={candidates.error.message} /> : null}
    <div className="flex flex-wrap items-center gap-2 text-xs">
      <span>{candidates.isPending ? "Loading active listings…" : candidates.data?.total != null ? plural(candidates.data.total, "active listing") : `${plural(rows.length, "listing")} shown`}</span>
      <Button className={TOUCH} size="xs" variant="ghost" disabled={run.isPending || candidates.isFetching} onClick={() => void candidates.refetch()}>Refresh listings</Button>
      <Button className={TOUCH} size="xs" variant="ghost" disabled={run.isPending || allBusy || candidates.isPlaceholderData || !available.length} onClick={() => setSelected(available)}>Select this page</Button>
      <Button className={TOUCH} size="xs" variant="outline" disabled={run.isPending || allBusy || candidates.isPlaceholderData || !selected.length} onClick={() => run.mutate(selected.map((id) => ({ id })))}>Import selected ({selected.length})</Button>
      <Button className={TOUCH} size="xs" variant="outline" disabled={run.isPending || allBusy || candidates.isPlaceholderData || !linkable.length} onClick={() => run.mutate(linkable)}>Link matches on this page ({linkable.length})</Button>
      {run.isPending ? <Button className={TOUCH} size="xs" variant="ghost" disabled={stopping} onClick={() => { stop.current = true; setStopping(true); }}>
        {stopping ? "Stopping after this listing…" : "Stop after this listing"}</Button> : null}
    </div>
    {rows.length ? <ul aria-busy={candidates.isPlaceholderData || undefined} className="divide-y divide-border rounded-lg border border-border px-3">
      {rows.map((row) => {
        const localId = results[row.id]?.conversation_id || row.conversation_id;
        return <li key={row.id} className="flex flex-wrap items-center gap-x-3 gap-y-2 py-3 text-sm">
          {/* On a phone the actions wrap below the listing instead of squeezing it. */}
          <div className="flex min-w-0 basis-full items-center gap-3 sm:basis-0 sm:flex-1">
          <Checkbox aria-label={`Select ${row.title}`} checked={selected.includes(row.id)} disabled={run.isPending || candidates.isPlaceholderData || Boolean(row.reason) || Boolean(localId)}
            onCheckedChange={(next) => setSelected(next === true ? [...selected, row.id] : selected.filter((id) => id !== row.id))} />
          <div className="min-w-0 flex-1 break-words"><p className="font-medium">{row.title}</p>
            <p className="text-xs text-muted-foreground">{row.id}{row.price != null ? ` · $${row.price}` : ""}{row.quantity != null ? ` · ${row.quantity} available` : ""}</p>
            {row.reason ? <p className="text-xs text-muted-foreground">{row.reason}</p> : null}
            {row.match && !localId ? <p className="text-xs">Looks like “{row.match.title}” in Anteroom{row.match.price_differs && row.match.price != null ? ` (priced $${row.match.price} there)` : ""}. Link it to that item, or tick the box to import a new item.</p> : null}
          </div>
          </div>
          {row.match && !localId ? <>
            <Button className={TOUCH} size="xs" variant="ghost" disabled={run.isPending} onClick={() => onOpenListing(row.match!.conversation_id)}>Compare</Button>
            <Button className={TOUCH} size="xs" variant="outline" disabled={run.isPending || allBusy || candidates.isPlaceholderData} onClick={() => run.mutate([{ id: row.id, link: row.match!.conversation_id }])}>Link to this item</Button>
          </> : null}
          {localId ? <Button className={TOUCH} size="xs" variant="outline" disabled={run.isPending} onClick={() => onOpenListing(localId)}>Open item</Button> : null}
        </li>;
      })}
    </ul> : candidates.isSuccess ? <PageNote>No active listings on this page.</PageNote> : null}
    <div className="flex items-center gap-2 text-xs"><span>Page {page}</span>
      <Button className={TOUCH} size="xs" variant="outline" disabled={page === 1 || run.isPending || candidates.isFetching} onClick={() => goTo(page - 1)}>Previous</Button>
      <Button className={TOUCH} size="xs" variant="outline" disabled={!candidates.data?.has_more || run.isPending || candidates.isFetching} onClick={() => goTo(page + 1)}>Next</Button>
    </div>
    {run.isPending ? <p role="status" className="text-sm">Importing listings and photos…</p> : null}
    {imported.length ? <div className="space-y-2" role="status">
      {imported.map((result) => <div key={result.listing_id} className="rounded-lg border border-border p-3 text-xs">
        <p>{result.listing_id}: {result.linked ? "Linked" : result.reused ? "Already in Anteroom" : "Imported"} · {plural(result.photo_count, "photo")}</p>
        {result.warnings.map((warning) => <p key={warning} className="text-muted-foreground">{warning}</p>)}
        <Button className={TOUCH} size="xs" variant="ghost" disabled={run.isPending} onClick={() => onOpenListing(result.conversation_id)}>Open item</Button>
      </div>)}
    </div> : null}
    {Object.entries(errors).map(([id, message]) => <PageError key={id} message={`${id}: ${message}`} />)}
  </PageSection>;
}

const plural = (count: number, one: string, many = `${one}s`) => `${count} ${count === 1 ? one : many}`;

function summary(run: ImportAllRun) {
  return [`${run.imported} imported`, `${run.alreadyIn} already in Anteroom`,
    run.held ? `${run.held} to review` : "", run.skipped ? `${run.skipped} not supported` : "",
    run.failures.length ? `${run.failures.length} failed` : ""].filter(Boolean).join(" · ");
}

/** One line per distinct message, so a dropped connection or a common gap does not repeat for every listing. */
function grouped(entries: ImportAllRun["failures"], skip?: string | null) {
  const groups = new Map<string, string[]>();
  for (const entry of entries) groups.set(entry.message, [...(groups.get(entry.message) ?? []), entry.title]);
  return [...groups].filter(([message]) => message !== skip)
    .map(([message, titles]) => ({ message, text: titles.length === 1 ? `${titles[0]}: ${message}` : `${titles.length} listings: ${message}` }));
}

/** Import every active listing at once; listings that look like existing items wait for the seller. */
function ImportAll({ name, run, busy, disabled, reviews, reviewing, results, onStart, onStop, onImport, onNotAMatch, onOpenListing }: {
  name: string; run: ImportAllRun | undefined; busy: boolean; disabled: boolean; reviews: ImportReview[]; reviewing: boolean;
  results: Record<string, MarketplaceImportResult>; onStart: () => void; onStop: () => void;
  onImport: (id: string, link?: string) => void; onNotAMatch: (id: string) => void; onOpenListing: (id: string) => void;
}) {
  const status = !run ? null
    : run.status === "running" ? `Importing page ${run.page}… ${summary(run)}`
    : run.status === "stopping" ? `Stopping after this listing… ${summary(run)}`
    : run.status === "stopped" ? `Stopped. ${summary(run)}`
    : run.status === "failed" ? `Stopped on page ${run.page}. ${summary(run)}`
    : `Finished ${plural(run.page, "page")}. ${summary(run)}`;
  const review = reviews.filter((row) => !results[row.listing_id]);
  return <div className="space-y-2">
    <div className="flex flex-wrap items-center gap-2 text-xs">
      {busy ? <Button className={TOUCH} size="xs" variant="outline" disabled={run?.status === "stopping"} onClick={onStop}>Stop after this listing</Button>
        : <Button className={TOUCH} size="sm" disabled={disabled} onClick={onStart}>{run ? "Import all again" : "Import all active listings"}</Button>}
      <p role="status" className="tabular-nums text-muted-foreground">{status}</p>
    </div>
    {run?.error ? <PageError message={`${run.error} Listings already imported were kept; run it again to continue.`} /> : null}
    {/* The run's own error already says why it stopped. */}
    {grouped(run?.failures ?? [], run?.error).map(({ message, text }) => <PageError key={message} message={text} />)}
    {grouped(run?.warnings ?? []).map(({ message, text }) => <PageNote key={message}>{text}</PageNote>)}
    {review.length ? <div className="space-y-1">
      <p className="text-sm font-medium">{review.length === 1 ? "1 listing looks like an item" : `${review.length} listings look like items`} already in Anteroom</p>
      <ul className="divide-y divide-border rounded-lg border border-border px-3">
        {review.map((row) => <li key={row.id} className="flex flex-wrap items-center gap-x-3 gap-y-2 py-3 text-sm">
          {/* On a phone the actions wrap below the listing instead of squeezing it. */}
          <div className="min-w-0 basis-full break-words sm:basis-0 sm:flex-1"><p className="font-medium">{row.title}</p>
            <p className="text-xs text-muted-foreground">Looks like “{row.match.title}”{row.match.price_differs && row.match.price != null ? ` (priced $${row.match.price} in Anteroom)` : ""}{row.price != null ? ` · $${row.price} on ${name}` : ""}</p>
          </div>
          <Button className={TOUCH} size="xs" variant="ghost" onClick={() => onOpenListing(row.match.conversation_id)}>Compare</Button>
          <Button className={TOUCH} size="xs" variant="ghost" disabled={reviewing || busy} onClick={() => onNotAMatch(row.id)}>Not the same item</Button>
          <Button className={TOUCH} size="xs" variant="ghost" disabled={reviewing || busy} onClick={() => onImport(row.listing_id)}>Import as new</Button>
          <Button className={TOUCH} size="xs" variant="outline" disabled={reviewing || busy} onClick={() => onImport(row.listing_id, row.match.conversation_id)}>Link to this item</Button>
        </li>)}
      </ul>
    </div> : null}
  </div>;
}
