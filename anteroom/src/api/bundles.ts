export interface BundleMarketplaceSupport {
  supported: boolean;
  reason: string | null;
}

export interface BundleComponentInfo {
  conversation_id: string;
  title: string;
  status: string;
  quantity: number;
  cost_cents: number | null;
}

export interface BundleView {
  conversation_id: string;
  components: BundleComponentInfo[];
  cost_cents: number | null;
  is_live: boolean;
  is_sold: boolean;
  marketplace_support: Record<string, BundleMarketplaceSupport>;
}

export interface BundlePreviewRow {
  conversation_id: string;
  title: string;
  quantity: number;
  price: number | null;
  cost_cents: number | null;
  photo_count: number;
  skip_reason: string | null;
}

export interface BundlePreviewResponse {
  rows: BundlePreviewRow[];
  eligible_count: number;
  suggested_title: string;
  suggested_price: number | null;
  total_cost_cents: number | null;
  total_photo_count: number;
  marketplace_support: Record<string, BundleMarketplaceSupport>;
}

export interface BundleCreateInput {
  request_id: string;
  component_ids: string[];
  title: string;
  price: number;
  sku?: string;
  quantity?: number;
  include_photos?: boolean;
}

export interface BundleCreateResponse {
  conversation_id: string;
  bundle: BundleView;
}

export interface BundleComponentsUpdateInput {
  confirm: boolean;
  components: Array<{
    conversation_id: string;
    quantity: number;
    cost_cents: number | null;
  }>;
}
