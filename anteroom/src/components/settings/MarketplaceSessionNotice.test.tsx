// @vitest-environment happy-dom
import { act } from "react";
import { createRoot } from "react-dom/client";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { api } from "../../api/client";
import { desktopRuntime, WorkspaceRuntimeProvider } from "../../app/runtime";
import type { ExtensionSessions } from "../../api/marketplaceSessions";
import { ToastProvider, toastManager } from "../ui/toast";
import { MarketplaceSessionNotice } from "./MarketplaceSessionNotice";

(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

async function flush() {
  for (let i = 0; i < 6; i += 1) {
    await act(async () => {
      await Promise.resolve();
      await new Promise((resolve) => setTimeout(resolve, 10));
    });
  }
}

beforeEach(() => {
  localStorage.clear();
});

afterEach(() => {
  vi.restoreAllMocks();
  for (const button of document.querySelectorAll('[data-slot="toast-close"]')) {
    (button as HTMLButtonElement).click();
  }
  document.body.innerHTML = "";
});

describe("MarketplaceSessionNotice", () => {
  it("does not emit a Chrome sign-in toast while Chrome is disconnected, and closes an active toast on recovery", async () => {
    localStorage.setItem("chrome-marketplace-sign-ins", JSON.stringify(["depop", "poshmark"]));

    const disconnected: ExtensionSessions = {
      chrome_connected: false,
      chrome_sessions: {
        depop: { state: "unknown", expires_at: null, label: null, expiring: false },
        poshmark: { state: "unknown", expires_at: null, label: null, expiring: false },
        mercari: { state: "unknown", expires_at: null, label: null, expiring: false },
      },
      sessions: {
        depop: { state: "signed_out", expires_at: null, label: null, expiring: false, mode: "cloud", cloud_available: true, cloud_connected: false, cloud_state: "signed_out" },
        poshmark: { state: "unknown", expires_at: null, label: null, expiring: false, mode: "chrome", cloud_available: true, cloud_connected: false, cloud_state: "signed_out" },
        mercari: { state: "unknown", expires_at: null, label: null, expiring: false },
      },
    };
    const depopSignedOut: ExtensionSessions = {
      chrome_connected: true,
      chrome_sessions: {
        depop: { state: "signed_out", expires_at: null, label: null, expiring: false },
        poshmark: { state: "signed_in", expires_at: null, label: "seller", expiring: false },
        mercari: { state: "signed_in", expires_at: null, label: "seller", expiring: false },
      },
      sessions: {
        depop: { state: "signed_out", expires_at: null, label: null, expiring: false, mode: "chrome", cloud_available: true, cloud_connected: false, cloud_state: "signed_out" },
        poshmark: { state: "signed_in", expires_at: null, label: "seller", expiring: false, mode: "chrome", cloud_available: true, cloud_connected: false, cloud_state: "signed_out" },
        mercari: { state: "signed_in", expires_at: null, label: "seller", expiring: false },
      },
    };
    const recovered: ExtensionSessions = {
      chrome_connected: true,
      chrome_sessions: {
        depop: { state: "signed_in", expires_at: null, label: "seller", expiring: false },
        poshmark: { state: "signed_in", expires_at: null, label: "seller", expiring: false },
        mercari: { state: "signed_in", expires_at: null, label: "seller", expiring: false },
      },
      sessions: {
        depop: { state: "signed_in", expires_at: null, label: "seller", expiring: false, mode: "chrome", cloud_available: true, cloud_connected: false, cloud_state: "signed_out" },
        poshmark: { state: "signed_in", expires_at: null, label: "seller", expiring: false, mode: "chrome", cloud_available: true, cloud_connected: false, cloud_state: "signed_out" },
        mercari: { state: "signed_in", expires_at: null, label: "seller", expiring: false },
      },
    };

    vi.spyOn(api.marketplaceSessions, "status")
      .mockResolvedValueOnce(disconnected)
      .mockResolvedValueOnce(depopSignedOut)
      .mockResolvedValueOnce(recovered)
      .mockResolvedValueOnce(depopSignedOut);

    const addSpy = vi.spyOn(toastManager, "add");
    const closeSpy = vi.spyOn(toastManager, "close");

    const client = new QueryClient({
      defaultOptions: { queries: { retry: false, staleTime: 0 }, mutations: { retry: false } },
    });
    const host = document.createElement("div");
    document.body.append(host);
    const root = createRoot(host);
    try {
      await act(async () => {
        root.render(
          <QueryClientProvider client={client}>
            <WorkspaceRuntimeProvider value={{ ...desktopRuntime, hosted: true, account: { id: "11111111-1111-4111-8111-111111111111", email: "alice@sandbox.test" } }}>
              <ToastProvider>
                <MarketplaceSessionNotice />
              </ToastProvider>
            </WorkspaceRuntimeProvider>
          </QueryClientProvider>,
        );
      });
      await flush();

      // Poll 1 (chrome_connected: false): no toast fires.
      expect(addSpy).toHaveBeenCalledTimes(0);

      // Poll 2 (genuine Chrome sign-out on Depop): warning toast opens.
      await act(async () => { await client.invalidateQueries({ queryKey: ["marketplace-sessions"] }); });
      await flush();
      expect(addSpy).toHaveBeenCalledTimes(1);
      expect(addSpy.mock.calls[0]?.[0].title).toBe("Depop needs a sign-in");
      const firstToastId = addSpy.mock.results[0]?.value;
      expect(document.body.textContent).toContain("Depop needs a sign-in");

      // Poll 3 (recovered to signed_in): existing toast is closed automatically.
      await act(async () => { await client.invalidateQueries({ queryKey: ["marketplace-sessions"] }); });
      await flush();
      expect(closeSpy).toHaveBeenCalledWith(firstToastId);

      // Poll 4 (a later genuine disconnect): can prompt again cleanly with one toast.
      await act(async () => { await client.invalidateQueries({ queryKey: ["marketplace-sessions"] }); });
      await flush();
      expect(addSpy).toHaveBeenCalledTimes(2);
      expect(document.querySelectorAll('[data-slot="toast-title"]')).toHaveLength(1);
    } finally {
      await act(async () => { root.unmount(); });
      client.clear();
    }
  });

  it("closes active session toasts when the notice unmounts", async () => {
    vi.spyOn(api.extension, "status").mockResolvedValue({
      connected: true,
      paired: true,
      expected_version: "0.2.107",
      version: "0.2.107",
      up_to_date: true,
      reload_pending: false,
      files_in_sync: true,
      version_mismatch: false,
      load_path: "/tmp/ext",
    });
    localStorage.setItem("chrome-marketplace-sign-ins", JSON.stringify(["mercari"]));
    vi.spyOn(api.marketplaceSessions, "status").mockResolvedValue({
      sessions: {
        depop: { state: "signed_in", expires_at: null, label: "seller", expiring: false },
        poshmark: { state: "signed_in", expires_at: null, label: "seller", expiring: false },
        mercari: { state: "signed_out", expires_at: null, label: null, expiring: false },
      },
    });
    const addSpy = vi.spyOn(toastManager, "add");
    const closeSpy = vi.spyOn(toastManager, "close");

    const client = new QueryClient({
      defaultOptions: { queries: { retry: false, staleTime: 0 }, mutations: { retry: false } },
    });
    const host = document.createElement("div");
    document.body.append(host);
    const root = createRoot(host);
    try {
      await act(async () => {
        root.render(
          <QueryClientProvider client={client}>
            <WorkspaceRuntimeProvider value={desktopRuntime}>
              <ToastProvider>
                <MarketplaceSessionNotice />
              </ToastProvider>
            </WorkspaceRuntimeProvider>
          </QueryClientProvider>,
        );
      });
      await flush();
      expect(addSpy).toHaveBeenCalledTimes(1);
      const toastId = addSpy.mock.results[0]?.value;

      await act(async () => { root.unmount(); });
      expect(closeSpy).toHaveBeenCalledWith(toastId);
    } finally {
      client.clear();
    }
  });
});
