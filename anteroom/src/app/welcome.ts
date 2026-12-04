export function welcomeStorageKey(sellerId: string): string {
  return `anteroom:welcome-seen:${sellerId}`;
}

export function showWelcomeOnEntry(search: string, sellerId?: string): boolean {
  const params = new URLSearchParams(search);
  if (["listing", "oauth_state_id", "claim", "code"].some((key) => params.has(key))) return false;
  if (params.get("welcome") === "sunrise") return true;
  if (!sellerId) return false;
  try {
    return localStorage.getItem(welcomeStorageKey(sellerId)) !== "1";
  } catch {
    return true;
  }
}

export function markWelcomeSeen(sellerId: string): void {
  try {
    localStorage.setItem(welcomeStorageKey(sellerId), "1");
  } catch {
    // The seller can still continue when browser storage is disabled.
  }
}
