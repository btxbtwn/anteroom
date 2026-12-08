import { CircleAlertIcon } from "lucide-react";
import type { Job } from "../../api/types";
import { Alert, AlertAction, AlertDescription, AlertTitle } from "../ui/alert";
import { Button } from "../ui/button";
import { isResumableGenerateFailure } from "./chatStream";

const MISSING_PROVIDER_RE =
  /no (?:listing )?(?:ai )?provider|not configured|provider.*not ready|api key.*missing|add an api key|sign in with chatgpt|sign in to.*provider|no api key|configure.*provider|HTTP (?:401|403)\b|not signed in/i;

export function isMissingProviderError(text: string): boolean {
  return MISSING_PROVIDER_RE.test(text || "");
}

function streamErrorHint(activeProbe: Job | undefined, streamText: string): string {
  if (activeProbe) {
    return isResumableGenerateFailure(streamText || "")
      ? "Anteroom is still reading marketplace fields in Chrome. Retry reconnects — cancel only if Chrome is stuck."
      : "Anteroom is still reading marketplace fields in Chrome. Cancel it here if Chrome is stuck, then retry.";
  }
  if (/connection dropped/i.test(streamText || "")) {
    return "The connection dropped before the response finished. Retry to reconnect if Anteroom is still generating.";
  }
  if (/timed out during|category selection timed out/i.test(streamText || "")) {
    return "Generating took too long and timed out. Retry to try again.";
  }
  if (isMissingProviderError(streamText)) {
    return "Set up an AI provider in Settings → Providers, then retry.";
  }
  if (/HTTP 5\d\d/i.test(streamText || "")) {
    return "Anteroom hit an error before the AI answered. Retry, or check Settings → Logs if it keeps happening.";
  }
  if (/string too long|context[_ ]length|maximum context|request too large|HTTP 413/i.test(streamText || "")) {
    return "This listing has too much data for the AI provider’s request limit. Try fewer photos or shorter notes, then retry.";
  }
  if (/HTTP \d+/i.test(streamText || "")) {
    return "The AI provider returned an error. Check your provider settings or try again.";
  }
  return "";
}

/** A generate or send that ended in an error, with what to do next. */
export function StreamErrorPanel({
  streamText,
  activeProbe,
  busy,
  canRetry,
  onCancelDiscovery,
  onRetry,
  onOpenProviders,
}: {
  streamText: string;
  activeProbe: Job | undefined;
  busy: boolean;
  canRetry: boolean;
  onCancelDiscovery: () => Promise<void>;
  onRetry: () => Promise<void>;
  onOpenProviders?: () => void;
}) {
  const missingProvider = isMissingProviderError(streamText);
  const errorHint = streamErrorHint(activeProbe, streamText);
  return (
    <Alert variant="error" role="alert" className="my-2">
      <CircleAlertIcon />
      <AlertTitle className="whitespace-pre-wrap break-words">{streamText}</AlertTitle>
      {errorHint ? <AlertDescription>{errorHint}</AlertDescription> : null}
      <AlertAction>
        {missingProvider && onOpenProviders ? (
          <Button type="button" size="xs" variant="default" onClick={onOpenProviders}>
            Open AI Settings
          </Button>
        ) : null}
        {activeProbe ? (
          <Button type="button" size="xs" variant="outline" onClick={() => { void onCancelDiscovery(); }} disabled={busy}>
            Cancel
          </Button>
        ) : null}
        <Button
          type="button"
          size="xs"
          variant={missingProvider && onOpenProviders ? "outline" : "default"}
          onClick={() => { void onRetry(); }}
          disabled={busy || !canRetry}
        >
          {busy ? "Retrying…" : activeProbe ? "Cancel & retry" : "Retry"}
        </Button>
      </AlertAction>
    </Alert>
  );
}

/** The chat has messages but never produced a listing. */
export function UnfinishedGenerationPanel({
  probeActive,
  onCancelDiscovery,
  onRetry,
}: {
  probeActive: boolean;
  onCancelDiscovery: () => Promise<void>;
  onRetry: () => Promise<void>;
}) {
  return (
    <Alert variant="error" className="my-2">
      <CircleAlertIcon />
      <AlertTitle>Listing generation did not finish.</AlertTitle>
      {probeActive ? (
        <AlertDescription>Marketplace fields are still loading in Chrome. Cancel here, then retry.</AlertDescription>
      ) : null}
      <AlertAction>
        {probeActive ? (
          <Button type="button" size="xs" variant="outline" onClick={() => { void onCancelDiscovery(); }}>
            Cancel
          </Button>
        ) : null}
        <Button type="button" size="xs" onClick={() => { void onRetry(); }}>
          {probeActive ? "Cancel & retry" : "Retry"}
        </Button>
      </AlertAction>
    </Alert>
  );
}
