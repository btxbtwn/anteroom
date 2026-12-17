import { useId, useState } from "react";
import { useMutation, useQueryClient } from "@tanstack/react-query";
import { FlagIcon } from "lucide-react";
import { api } from "../api/client";
import { refreshInventory } from "../api/inventoryRefresh";
import type { Conversation, ConversationSummary } from "../api/types";
import { PriceDialog } from "./PriceDropParts";
import { Button } from "./ui/button";
import { Textarea } from "./ui/textarea";
import { toastManager } from "./ui/toast";

export function useEditFlags() {
  const client = useQueryClient();
  return useMutation({
    mutationFn: api.conversations.setEditFlags,
    onSuccess: async (saved, input) => {
      // Keep a read started before this write from restoring the old flags.
      await client.cancelQueries({ queryKey: ["conversations"], exact: true });
      const updates = new Map(saved.map((row) => [row.id, row.edit_flag_reason]));
      client.setQueryData<ConversationSummary[]>(["conversations"], (rows) => rows?.map((row) => {
        const reason = updates.get(row.id);
        return reason === undefined ? row : { ...row, edit_flag_reason: reason };
      }));
      for (const [id, edit_flag_reason] of updates) {
        client.setQueryData<Conversation>(["conversation", id], (row) => row && { ...row, edit_flag_reason });
      }
      refreshInventory(client);
      if (updates.size < new Set(input.ids).size) {
        toastManager.add({ type: "error", title: "Some selected listings are no longer available" });
      }
    },
    onError: (error: Error) => {
      toastManager.add({ type: "error", title: "Could not save listing flags", description: error.message });
    },
  });
}

export function ListingEditFlag({ reason }: { reason: string }) {
  const label = reason ? `Flagged for edit. ${reason}` : "Flagged for edit";
  return <span role="img" aria-label={label} title={label} className="inline-flex shrink-0 text-muted-foreground">
    <FlagIcon aria-hidden="true" className="size-3.5 fill-current" />
  </span>;
}

export function EditFlagReasonDialog({ id, title, reason, onClose }: {
  id: string;
  title: string;
  reason: string;
  onClose: () => void;
}) {
  const fieldId = useId();
  const [draft, setDraft] = useState(reason);
  const save = useEditFlags();
  return <PriceDialog title="Edit flag reason" description={title} busy={save.isPending} onClose={onClose} footer={
    <>
      <Button variant="ghost" disabled={save.isPending} onClick={onClose}>Cancel</Button>
      <Button disabled={save.isPending} onClick={() => save.mutate({ ids: [id], flagged: true, reason: draft }, { onSuccess: onClose })}>
        {save.isPending ? "Saving…" : "Save reason"}
      </Button>
    </>
  }>
    <label htmlFor={fieldId} className="block font-medium">Reason (optional)</label>
    <Textarea id={fieldId} maxLength={500} value={draft} onChange={(event) => setDraft(event.target.value)} />
  </PriceDialog>;
}
