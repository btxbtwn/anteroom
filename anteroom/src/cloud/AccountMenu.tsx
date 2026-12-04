import { useId, useState, type FormEvent } from "react";
import { UserRound } from "lucide-react";
import { Popover, PopoverPopup, PopoverTrigger } from "../components/ui/popover";
import { Button } from "../components/ui/button";
import { Input } from "../components/ui/input";
import { Label } from "../components/ui/label";
import { DISPLAY_NAME_MAX_LENGTH, normalizeDisplayName } from "./accountName";
import { api } from "../api/client";
import { confirmDialog } from "../ui/confirmDialog";
import { ChromeConnection } from "./ChromeConnection";
import { useChromeBridge } from "../app/chromeBridge";
import { ACCOUNT_DELETION_MESSAGE } from "./accountDeletion";
import type { BrowserAccount } from "../api/cloudExtension";

/** The profile button in the top bar, with the extension connection, Sign out and Delete account. */
export function AccountMenu({ account, displayName, onSaveDisplayName, canDelete, onSignOut }: {
  account: BrowserAccount;
  displayName: string;
  onSaveDisplayName: (name: string) => Promise<void>;
  canDelete: boolean;
  onSignOut: () => void;
}) {
  // The workspace owns the Bridge connection and its relay; the menu only shows it.
  const bridge = useChromeBridge();
  const initial = account.email.trim().charAt(0).toUpperCase();
  const nameId = useId();
  const [editedName, setEditedName] = useState<string | null>(null);
  const [savingName, setSavingName] = useState(false);
  const [nameStatus, setNameStatus] = useState("");
  const [nameError, setNameError] = useState("");
  const name = editedName ?? displayName;

  async function saveName(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const savedName = normalizeDisplayName(name);
    if (savingName || savedName === displayName) return;
    setSavingName(true);
    setNameStatus("");
    setNameError("");
    try {
      await onSaveDisplayName(savedName);
      setEditedName(null);
      setNameStatus("Display name saved.");
    } catch {
      setNameError("Could not save your display name. Try again.");
    } finally {
      setSavingName(false);
    }
  }

  const [deleting, setDeleting] = useState(false);
  const [error, setError] = useState("");
  async function deleteAccount() {
    if (!await confirmDialog(ACCOUNT_DELETION_MESSAGE, { variant: "destructive", confirmLabel: "Delete account" })) return;
    setDeleting(true);
    setError("");
    try {
      await api.account.delete();
      // The account is gone; only this browser's copy of the session is left to clear.
      onSignOut();
    } catch (failure) {
      setError(failure instanceof Error ? failure.message : "Could not delete your account. Try again.");
      setDeleting(false);
    }
  }
  return <Popover>
    <PopoverTrigger className="cloud-profile" aria-label="Account" title={account.email || "Account"}>
      {initial || <UserRound size={16} aria-hidden/>}
    </PopoverTrigger>
    {/* Kept mounted while closed, so an outdated Bridge can say so without a click. */}
    <PopoverPopup keepMounted align="end" width="md" padding="compact" className="cloud-profile-menu">
      {account.email && <p className="cloud-profile-email">{account.email}</p>}
      <form className="space-y-2" onSubmit={(event) => void saveName(event)}>
        <Label htmlFor={nameId}>Display name</Label>
        <div className="flex items-center gap-2">
          <Input id={nameId} autoComplete="nickname" maxLength={DISPLAY_NAME_MAX_LENGTH}
            value={name} onChange={(event) => {
              setEditedName(event.target.value);
              setNameStatus("");
              setNameError("");
            }} disabled={savingName || deleting} />
          <Button size="sm" variant="outline" type="submit"
            disabled={savingName || deleting || normalizeDisplayName(name) === displayName}>
            {savingName ? "Saving…" : "Save name"}
          </Button>
        </div>
        {nameStatus && <p role="status" className="text-xs text-muted-foreground">{nameStatus}</p>}
        {nameError && <p role="alert" className="text-xs text-destructive-foreground">{nameError}</p>}
      </form>
      {bridge && <ChromeConnection bridge={bridge}/>}
      <button type="button" className="cloud-profile-signout" onClick={onSignOut} disabled={deleting || savingName}>Sign out</button>
      {canDelete && <button type="button" className="cloud-profile-delete" onClick={() => void deleteAccount()} disabled={deleting || savingName}>
        {deleting ? "Deleting account…" : "Delete account…"}
      </button>}
      {error && <p className="cloud-profile-error" role="alert">{error}</p>}
      <nav className="cloud-profile-links" aria-label="Legal and support">
        <a href="/privacy" target="_blank" rel="noreferrer">Privacy</a>
        <a href="/terms" target="_blank" rel="noreferrer">Terms</a>
        <a href="mailto:support@myanteroom.com">Support</a>
      </nav>
    </PopoverPopup>
  </Popover>;
}
