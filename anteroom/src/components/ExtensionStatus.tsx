type ExtensionStatusData = {
  connected?: boolean;
  up_to_date?: boolean;
  expected_version?: string | null;
  version?: string | null;
  load_path?: string | null;
  duplicate_bridge?: boolean;
  runs_marketplace_actions?: boolean;
};

/** What Settings → Connections says about Anteroom Bridge. */
export function extensionConnection(data: ExtensionStatusData | undefined): {
  label: string;
  detail: string;
  tone: "success" | "warning" | "muted";
} {
  const connected = Boolean(data?.connected);
  // An earlier Bridge keeps working as long as it can run marketplace actions.
  const outdated = connected && data?.runs_marketplace_actions === false;
  const earlier = connected && data?.up_to_date === false;
  if (data?.duplicate_bridge) {
    return {
      label: "Two copies loaded",
      tone: "warning",
      detail: [
        "Chrome has more than one copy of Anteroom Bridge, and they take turns on the connection, so form reads and listing checks can come back empty.",
        data?.load_path ? `Keep one copy (or the folder at ${data.load_path}) and remove the others.` : "Keep one copy and remove the others.",
        "Open chrome://extensions, remove the extra copy, then press Connect Chrome.",
      ].join(" "),
    };
  }
  if (outdated) {
    const expected = data?.expected_version || null;
    const running = data?.version || null;
    return {
      label: "Outdated",
      tone: "warning",
      detail: [
        expected ? `This Anteroom build expects Anteroom Bridge ${expected}.` : "This Anteroom build expects a newer Anteroom Bridge.",
        running ? `Chrome is running ${running}.` : "Chrome is running an older copy.",
        "Update Anteroom Bridge from the Chrome Web Store, then press Connect Chrome.",
      ].join(" "),
    };
  }
  if (earlier) {
    return {
      label: "Connected",
      tone: "success",
      detail: [
        data?.version ? `Chrome is running Anteroom Bridge ${data.version}, which still works.` : "Chrome is running an earlier Anteroom Bridge, which still works.",
        "Update from the Chrome Web Store when you want the newest copy.",
      ].join(" "),
    };
  }
  if (connected) {
    return {
      label: "Connected",
      tone: "success",
      detail: "Chrome is running Anteroom Bridge.",
    };
  }
  return {
    label: "Offline",
    tone: "muted",
    detail: "Anteroom Bridge is not connected. Install it in Chrome and press Connect Chrome.",
  };
}
