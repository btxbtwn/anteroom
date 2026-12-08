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

interface Window {
  firebase?: any;
}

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

declare var AnteroomCloudMarketplaceProtocol: any;
declare var AnteroomBridgeConfig: any;
declare var AnteroomCloudApprovals: any;
declare var AnteroomCloudConnection: any;
declare var AnteroomCloudMarketplaceActions: any;
declare var AnteroomCloudMarketplaceForms: any;
declare var AnteroomDepopNative: any;
declare var AnteroomDirectCheck: any;
declare var AnteroomMarketplaceCatalog: any;
declare var AnteroomMarketplaceDelete: any;
declare var AnteroomMarketplaceFetch: any;
declare var AnteroomMarketplaceImport: any;
declare var AnteroomMarketplaceLikes: any;
declare var AnteroomMarketplaceNetwork: any;
declare var AnteroomMarketplaceOrderHistory: any;
declare var AnteroomMarketplacePromotions: any;
declare var AnteroomMarketplaceSales: any;
declare var AnteroomMarketplaceSessions: any;
declare var AnteroomMarketplaceTabs: any;
declare var AnteroomMercariNative: any;
declare var AnteroomNativeForms: any;
declare var AnteroomNativeMarketplaces: any;
declare var AnteroomPoshmarkNative: any;
declare var AnteroomVendooApi: any;
