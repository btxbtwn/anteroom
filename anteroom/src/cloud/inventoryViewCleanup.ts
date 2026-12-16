import { forgetInventoryViewState } from "../lib/inventoryViewStorage";

/** Clear table/sidebar view state before another hosted account can render or the sign-in page reloads. */
export function clearHostedInventoryView(): void {
  forgetInventoryViewState();
}
