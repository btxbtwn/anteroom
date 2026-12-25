import type { ReactNode } from "react";
import { CheckIcon, CopyIcon } from "lucide-react";
import { Button } from "../ui/button";
import { useCopyToClipboard } from "../ui/useCopyToClipboard";
import { SettingsCode } from "./SettingsLayout";

export function CopyableSettingsCode({ value, label, failureLabel, resetMs, children }: {
  value: string;
  label: string;
  failureLabel?: string;
  resetMs?: number;
  children?: ReactNode;
}) {
  const { copyToClipboard, isCopied, failed } = useCopyToClipboard(resetMs);
  return (
    <div className="flex min-w-0 items-center gap-1 rounded-md border border-border/70 bg-muted/40 py-0.5 pr-0.5 pl-2">
      <SettingsCode className="min-w-0 flex-1 truncate bg-transparent px-0">{value}</SettingsCode>
      <Button size="xs" variant="ghost-muted" disabled={!value} onClick={() => void copyToClipboard(value)}>
        {isCopied ? <CheckIcon /> : <CopyIcon />}
        {isCopied ? "Copied" : failed && failureLabel ? failureLabel : label}
      </Button>
      {children}
    </div>
  );
}
