import { isMacPlatform } from "./platform";

/** ⌘J on a Mac, Ctrl+J elsewhere. */
export function isChatToggleShortcut(
  event: Pick<KeyboardEvent, "key" | "metaKey" | "ctrlKey" | "altKey" | "shiftKey">,
  mac = isMacPlatform(),
) {
  const mod = mac ? event.metaKey && !event.ctrlKey : event.ctrlKey && !event.metaKey;
  return mod && !event.altKey && !event.shiftKey && event.key.toLowerCase() === "j";
}
