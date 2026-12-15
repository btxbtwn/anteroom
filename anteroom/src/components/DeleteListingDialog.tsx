import { useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api } from "../api/client";
import { PriceDialog } from "./PriceDropParts";
import { PageError, PageNote } from "./WorkspacePage";
import { clearComposerDraft } from "./chat/composerDrafts";
import { Button } from "./ui/button";
import { toastManager } from "./ui/toast";

interface Props {
  conversationId: string;
  title: string;
  onClose: () => void;
  onDeleted: (conversationId: string) => void;
}

/**
 * Two-step reviewed deletion of one listing from Anteroom only.
 * Step 1 checks eligibility and shows what will be removed (plus any private
 * marketplace draft warning or server blocker). Step 2 explicitly confirms the
 * irreversible workspace deletion and rechecks eligibility on the server.
 */
export function DeleteListingDialog({ conversationId, title, onClose, onDeleted }: Props) {
  const client = useQueryClient();
  const [step, setStep] = useState<"review" | "confirm">("review");
  const [recheckError, setRecheckError] = useState<string | null>(null);

  const preview = useQuery({
    queryKey: ["delete-listing-preview", conversationId],
    queryFn: async () => {
      const result = await api.bulkDelete.preview([conversationId]);
      return result.rows[0] ?? null;
    },
    gcTime: 0,
    staleTime: 0,
    retry: false,
  });

  const remove = useMutation({
    mutationFn: (reviewToken: string) =>
      api.bulkDelete.delete([{ conversation_id: conversationId, review_token: reviewToken }]),
    retry: false,
    onSuccess: (result) => {
      if (result.deleted.includes(conversationId)) {
        clearComposerDraft(`listing:${conversationId}`);
        for (const key of ["conversations", "jobs", "analytics", "sales-ledger"]) {
          void client.invalidateQueries({ queryKey: [key] });
        }
        toastManager.add({ type: "success", title: "Listing deleted" });
        onDeleted(conversationId);
        onClose();
        return;
      }
      const skipped = result.skipped.find((entry) => entry.conversation_id === conversationId) ?? result.skipped[0];
      setRecheckError(skipped?.reason || "This listing could not be deleted.");
    },
    onError: (err: Error) => {
      setRecheckError(err.message || "Could not delete this listing.");
    },
  });

  const row = preview.data ?? null;
  const displayTitle = row?.title || title || "Untitled item";
  const blocked = Boolean(row?.skip_reason);
  const canContinue = Boolean(row?.review_token) && !blocked && !preview.isPending;
  const busy = preview.isPending || remove.isPending;

  const footer = step === "confirm" ? (
    <>
      <Button variant="outline" disabled={busy} onClick={() => { setRecheckError(null); setStep("review"); }}>
        Back
      </Button>
      <Button variant="outline" disabled={busy} onClick={onClose}>
        Cancel
      </Button>
      <Button
        variant="destructive"
        disabled={busy || !row?.review_token}
        onClick={() => {
          if (!row?.review_token) return;
          setRecheckError(null);
          remove.mutate(row.review_token);
        }}
      >
        {remove.isPending ? "Deleting…" : "Delete from Anteroom"}
      </Button>
    </>
  ) : blocked || preview.isError ? (
    <Button variant="outline" disabled={busy} onClick={onClose}>
      Close
    </Button>
  ) : (
    <>
      <Button variant="outline" disabled={busy} onClick={onClose}>
        Cancel
      </Button>
      <Button
        disabled={!canContinue}
        onClick={() => {
          setRecheckError(null);
          setStep("confirm");
        }}
      >
        Continue
      </Button>
    </>
  );

  return (
    <PriceDialog
      title={step === "confirm" ? "Confirm permanent deletion" : "Delete listing from Anteroom"}
      className="max-w-lg"
      busy={busy}
      onClose={onClose}
      footer={footer}
      description={
        step === "confirm"
          ? `Permanently delete "${displayTitle}" from Anteroom? This cannot be undone.`
          : "Deletes this listing, its photos, and its workspace history from Anteroom only. Nothing is published, delisted, or deleted on any marketplace."
      }
    >
      {preview.isPending ? <PageNote>Checking listing…</PageNote> : null}
      {preview.error ? (
        <PageError message={preview.error instanceof Error ? preview.error.message : "Could not check this listing."} />
      ) : null}
      {recheckError ? <PageError message={recheckError} /> : null}
      {row && step === "review" ? (
        <div className="space-y-3">
          <div className="space-y-1 rounded-lg border p-3">
            <p className="text-sm font-medium text-foreground">{displayTitle}</p>
            <p className="text-xs text-muted-foreground">
              Listing details, photos, chat, and workspace history in Anteroom will be permanently removed.
            </p>
          </div>
          {row.skip_reason ? <PageError message={row.skip_reason} /> : null}
          {row.warning ? (
            <p className="rounded-lg border border-warning/40 bg-warning/10 p-3 text-xs text-warning-foreground">
              {row.warning}
            </p>
          ) : null}
        </div>
      ) : null}
      {row && step === "confirm" ? (
        <div className="space-y-3">
          <p className="text-sm text-muted-foreground">
            Anteroom will recheck this listing before deleting it. Nothing will be published, delisted, or deleted on any marketplace.
          </p>
          {row.warning ? (
            <p className="rounded-lg border border-warning/40 bg-warning/10 p-3 text-xs text-warning-foreground">
              {row.warning}
            </p>
          ) : null}
        </div>
      ) : null}
    </PriceDialog>
  );
}
