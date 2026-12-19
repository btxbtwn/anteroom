import { installErrorReports } from "../api/errorReports";
import React, { useEffect, useState } from "react";
import { createRoot } from "react-dom/client";
import { createClient, type Session } from "@supabase/supabase-js";
import { PersistQueryClientProvider } from "@tanstack/react-query-persist-client";
import { createStudioQueryClient } from "../api/queryClient";
import { installHostedApiSession, studioFetch } from "../api/transport";
import { reachability } from "../api/databaseReachability";
import { DatabaseUnreachableBanner } from "../components/DatabaseUnreachableBanner";
import { forgetDeviceImages } from "../api/privateImages";
import { WorkspaceRuntimeProvider } from "../app/runtime";
import type { WorkspaceRuntime as HostedRuntime } from "../api/types";
import { AnchoredToastProvider, ToastProvider } from "../components/ui/toast";
import { AccountMenu } from "./AccountMenu";
import { ChromeBridgeProvider } from "./ChromeBridgeProvider";
import { cloudExtension } from "../api/cloudExtension";
import { applyTheme } from "../theme";
import { ErrorBoundary } from "../components/ErrorBoundary";
import { installChunkReload } from "../lib/chunkReload";
import { installUnsavedWorkGuard } from "../lib/unsavedWork";
import { installSoftwareKeyboard } from "../lib/softwareKeyboard";
import { isMacApp, markMacApp, useMacApp } from "../lib/macApp";
import { SIGN_IN_PATH, showsLanding } from "./landingRoute";
import { hasPublicAnalyticsLoaded } from "./publicAnalytics";
import { linkOpenedElsewhere } from "./authMessages";
import { followSellerChanges } from "./liveUpdates";
import { StartupScreen } from "./StartupScreen";
import { isConsentPage } from "./appConsent";
import { clearImportAll } from "../importAll";
import { setInventoryViewScope } from "../lib/inventoryViewStorage";
import { clearHostedInventoryView } from "./inventoryViewCleanup";
import { DEVICE_BUSTER, DEVICE_MAX_AGE_MS, clearDeviceWorkspace, devicePersister, forgetDeviceWorkspace, keepReadsForDevice, keepsOnDevice, saveRuntime, savedRuntime } from "./deviceCache";
import "./workspace.css";

// Signed-out visitors should not download the workspace, sign-in or connector code.
const App = React.lazy(() => import("../app/App").then((module) => ({ default: module.App })));
const SignIn = React.lazy(() => import("./SignIn").then((module) => ({ default: module.SignIn })));
const SetPassword = React.lazy(() => import("./SignIn").then((module) => ({ default: module.SetPassword })));
const Landing = React.lazy(() => import("./Landing").then((module) => ({ default: module.Landing })));
const ConnectorPage = React.lazy(() => import("./ConnectorPage").then((module) => ({ default: module.ConnectorPage })));
const AppConsentPage = React.lazy(() => import("./AppConsentPage").then((module) => ({ default: module.AppConsentPage })));

const url = import.meta.env.VITE_SUPABASE_URL;
const key = import.meta.env.VITE_SUPABASE_PUBLISHABLE_KEY;
if (!url || !key) throw new Error("The cloud build requires Supabase public configuration.");
const supabase = createClient(url, key, { auth: { flowType: "pkce" } });
const connectorMode = new URLSearchParams(window.location.search).has("connector");
// A reset link signs in while the client starts, before React subscribes, so
// listen now: the seller must choose a new password before the workspace opens.
let recovering = false;
supabase.auth.onAuthStateChange(event => { if (event === "PASSWORD_RECOVERY") recovering = true; });
// A link from another browser or the Mac app carries a code this browser cannot use.
const openedElsewhere = linkOpenedElsewhere(window.location.search);
const sandbox = import.meta.env.DEV && import.meta.env.VITE_ANTEROOM_SANDBOX === "1" && new URL(url).hostname === "127.0.0.1";
// Hosted view state is bound to the signed-in seller before the workspace mounts.
setInventoryViewScope(null);
installErrorReports();
applyTheme();
installSoftwareKeyboard(window);
markMacApp();
installChunkReload();
installUnsavedWorkGuard(window);

function CloudApp() {
  const [session, setSession] = useState<Session | null>(null);
  const [ready, setReady] = useState(false);
  const [error, setError] = useState("");
  const [newPassword, setNewPassword] = useState(false);
  const mac = useMacApp();
  useEffect(() => {
    const connect = () => {
      const native = (window as unknown as { pywebview?: { api?: { connect_chatgpt_worker?: (token: string | null, owner: string | null) => Promise<unknown> } } }).pywebview?.api;
      void native?.connect_chatgpt_worker?.(session?.access_token ?? null, session?.user.id ?? null)?.catch(() => {});
    };
    connect();
    window.addEventListener("pywebviewready", connect);
    return () => window.removeEventListener("pywebviewready", connect);
  }, [session?.access_token, session?.user.id]);
  useEffect(() => {
    let active = true;
    let received = false;
    let resolved = false;
    let previous: string | undefined;
    const accept = (value: Session | null) => {
      if (!active) return;
      if (previous && previous !== value?.user.id) {
        // The desktop workspace also has module-level stores. A new document
        // clears all of them before another account can render.
        // Let the Bridge revoke remembered approval before navigation unloads
        // the content script and can discard the disconnect message. Signing out
        // returns to the sign-in form, not the landing page.
        // The last seller's thumbnails and workspace kept on this device go with them.
        clearHostedInventoryView();
        void Promise.allSettled([cloudExtension({ id: previous, email: "" }).disconnect(), forgetDeviceImages(), forgetDeviceWorkspace()]).finally(() => {
          // The workspace may still be writing while the cleanup above runs.
          clearHostedInventoryView();
          window.location.replace(new URL(connectorMode ? "/?connector&sign-in" : SIGN_IN_PATH, window.location.origin).href);
        });
        return;
      }
      if (value && hasPublicAnalyticsLoaded()) {
        // Cross-tab sign-in while on the public landing page: reload into a clean
        // document so landing-only analytics (GA4 / Clarity) never run inside a
        // signed-in seller workspace.
        window.location.reload();
        return;
      }
      setInventoryViewScope(value?.user.id ?? null);
      if (!value && !resolved) {
        // A previous seller's session ended while the tab was closed: erase any kept workspace, view state and thumbnails.
        clearHostedInventoryView();
        void Promise.allSettled([clearDeviceWorkspace(), forgetDeviceImages()]);
      } else if (value && previous !== value.user.id) {
        // Keep this seller's caches and prune any other seller's leftover caches on this browser.
        void Promise.allSettled([clearDeviceWorkspace(value.user.id), forgetDeviceImages(value.user.id)]);
      }
      resolved = true;
      previous = value?.user.id;
      if (recovering && value) { recovering = false; setNewPassword(true); }
      setSession(value); setReady(true);
    };
    const { data: { subscription } } = supabase.auth.onAuthStateChange((_event, value) => { received = true; accept(value); });
    void supabase.auth.getSession().then(({ data, error }) => {
      if (openedElsewhere) window.history.replaceState(null, "", window.location.pathname);
      if (openedElsewhere && !data.session && active) setError("That email link opened in a different browser or app than the one that asked for it. If you just confirmed your email, sign in with your password.");
      else if (error && active) setError("Could not restore your session. Please sign in again.");
      if (!received) accept(data.session);
    }).catch(() => {
      if (!active) return;
      setError("Could not restore your session. Please sign in again.");
      if (!received) accept(null);
      else setReady(true);
    });
    return () => { active = false; subscription.unsubscribe(); };
  }, []);
  if (!ready) return <StartupScreen/>;
  if (session && newPassword) return (
    <React.Suspense fallback={<StartupScreen/>}>
      <SetPassword client={supabase} onDone={() => setNewPassword(false)}/>
    </React.Suspense>
  );
  if (session && isConsentPage(window.location.pathname)) return <ConsentWorkspace key={session.user.id} session={session}/>;
  if (session && connectorMode) return (
    <React.Suspense fallback={<StartupScreen/>}>
      <ConnectorPage email={session.user.email || "Your Anteroom account"} onSignOut={async () => {
        const { error } = await supabase.auth.signOut({ scope: "local" });
        if (error) throw error;
      }}/>
    </React.Suspense>
  );
  if (session) return <HostedWorkspace key={session.user.id} session={session}/>;
  if (!error && showsLanding(window.location.search, mac)) return (
    <React.Suspense fallback={<StartupScreen/>}>
      <Landing/>
    </React.Suspense>
  );
  return (
    <React.Suspense fallback={<StartupScreen/>}>
      <SignIn client={supabase} notice={error} sandbox={sandbox}/>
    </React.Suspense>
  );
}

function hostedApiSession(seller: string) {
  return {
    origin: window.location.origin,
    seller,
    accessToken: async () => {
      const { data, error } = await supabase.auth.getSession();
      if (error || data.session?.user.id !== seller) return null;
      return data.session.access_token;
    },
    unauthorized: () => { void supabase.auth.signOut({ scope: "local" }); },
  };
}

/** Approving an app (Claude, ChatGPT, Gemini) that asked to use Anteroom's MCP tools. */
function ConsentWorkspace({ session }: { session: Session }) {
  // The page calls Anteroom only when the seller answers, after this has run.
  useEffect(() => installHostedApiSession(hostedApiSession(session.user.id)), [session.user.id]);
  return (
    <React.Suspense fallback={<StartupScreen/>}>
      <AppConsentPage client={supabase} email={session.user.email || "your Anteroom account"}/>
    </React.Suspense>
  );
}

function HostedWorkspace({ session }: { session: Session }) {
  const [queryClient] = useState(() => {
    const client = createStudioQueryClient();
    keepReadsForDevice(client);
    return client;
  });
  const [persistOptions] = useState(() => ({
    persister: devicePersister(session.user.id),
    maxAge: DEVICE_MAX_AGE_MS,
    buster: DEVICE_BUSTER,
    dehydrateOptions: { shouldDehydrateQuery: keepsOnDevice },
  }));
  const [runtime, setRuntime] = useState<HostedRuntime | null>(null);
  const [error, setError] = useState("");
  // Import-all runs belong to this seller: none carries over to the next one signed in on this tab.
  useEffect(() => () => clearImportAll(), []);
  useEffect(() => {
    const refresh = { active: true, fresh: false, shown: false };
    // Open on the workspace saved from the last visit while the server confirms it.
    void savedRuntime<HostedRuntime>(session.user.id).then(saved => {
      if (refresh.active && saved && !refresh.fresh) { refresh.shown = true; setRuntime(saved); }
    });
    const remove = installHostedApiSession(hostedApiSession(session.user.id));
    const load = () => void studioFetch("/api/runtime").then(async response => {
      if (!response.ok) throw new Error("Could not open your workspace. Reload to try again.");
      const value = await response.json();
      refresh.fresh = true;
      if (refresh.active) { setError(""); setRuntime(value); }
      void saveRuntime(session.user.id, value);
    // Once the saved workspace is open, each screen reports its own failed refresh.
    }).catch(error => { if (refresh.active && !refresh.shown) setError(error.message); });
    load();
    // The database is back: open the workspace if it never loaded, and re-read what failed meanwhile.
    const stopRecovery = reachability.onRecovered(() => {
      if (!refresh.fresh) load();
      void queryClient.refetchQueries({ predicate: query => query.state.status === "error" });
    });
    return () => { refresh.active = false; stopRecovery(); reachability.reset(); remove(); queryClient.clear(); };
  }, [session.user.id, session.user.email, queryClient]);
  // Changes from the seller's other devices arrive live; polling covers any gap.
  // supabase-js refreshes the Realtime token itself, so a refresh need not resubscribe.
  const [liveToken] = useState(session.access_token);
  useEffect(() => followSellerChanges(supabase, session.user.id, liveToken, queryClient),
    [session.user.id, liveToken, queryClient]);
  const account = { id: session.user.id, email: session.user.email || "" };
  const controls = <div className="cloud-account"><AccountMenu account={account} canDelete={!!runtime?.features.includes("account_deletion")} onSignOut={() => void supabase.auth.signOut({ scope: "local" }).then(({ error }) => { if (error) setError("Could not sign out. Please try again."); })}/></div>;
  if (!runtime) return <><DatabaseUnreachableBanner/><StartupScreen error={error}/></>;
  const workspace = <PersistQueryClientProvider client={queryClient} persistOptions={persistOptions}><ToastProvider><AnchoredToastProvider>
    {error && <div role="alert">{error}</div>}<DatabaseUnreachableBanner/><React.Suspense fallback={<StartupScreen/>}><App/></React.Suspense>
  </AnchoredToastProvider></ToastProvider></PersistQueryClientProvider>;
  return <WorkspaceRuntimeProvider value={{ hosted: true, features: new Set(runtime.features), views: new Set(runtime.views), marketplaceForms: new Set(runtime.marketplace_forms), actionMarketplaces: new Set(runtime.action_marketplaces), accountControls: controls, account }}>
    {/* One Bridge connection for the whole workspace: every page reads it, and its relay runs whichever page is open.
        The Mac app's window has no Chrome extension; its own Chrome connection stays with this Mac's listings. */}
    {isMacApp() ? workspace : <ChromeBridgeProvider account={account}>{workspace}</ChromeBridgeProvider>}
  </WorkspaceRuntimeProvider>;
}

createRoot(document.getElementById("root")!).render(
  <React.StrictMode><ErrorBoundary label="Anteroom" className="h-dvh"><CloudApp/></ErrorBoundary></React.StrictMode>,
);
