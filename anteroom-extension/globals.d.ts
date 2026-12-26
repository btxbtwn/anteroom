// Chrome Extension (MV3) service-worker and content-script globals for checkJs.
declare const chrome: any;
declare const module: { exports: any } | undefined;
declare const require: ((id: string) => any) | undefined;
declare const importScripts: (...urls: string[]) => void;

// Shared globals wired across classic MV3 background & content scripts via importScripts().
declare var STUDIO_API_ORIGIN: string | undefined;
declare var CloudMarketplaceProtocol: any;
declare var CloudApprovals: any;
declare var refreshBridgeConfig: ((...args: any[]) => any) | undefined;
declare var hydrateBridgeConfig: ((...args: any[]) => any) | undefined;
declare var pinnedBridgeConfig: ((...args: any[]) => any) | undefined;
declare var currentBridgeConfig: ((...args: any[]) => any) | undefined;

interface Error {
  invalidSession?: boolean;
  marketplace_message?: string;
  fields?: any;
  retry_after_s?: number;
  code?: string;
  status?: number;
  cancelled?: boolean;
  rejected?: boolean;
  draft_gone?: boolean;
}
