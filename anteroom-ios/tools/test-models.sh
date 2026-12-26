#!/bin/bash
# Standalone Swift model checks shared by local and Xcode Cloud builds.
set -euo pipefail
cd "$(dirname "$0")/.."
if [[ -z "${RUNNER_TEMP:-}" ]]; then
  RUNNER_TEMP="$(mktemp -d)"
  trap 'rm -rf "$RUNNER_TEMP"' EXIT
fi

run_test() {
  local name="$1" binary="$RUNNER_TEMP/$2"
  shift 2
  echo "$name"
  xcrun swiftc "$@" -o "$binary"
  "$binary"
}

run_test "Test option picker search" option-tests Sources/Editor/OptionSearch.swift Tests/OptionSearchTests.swift
run_test "Test stream framing" stream-tests Sources/API/StreamFrame.swift Tests/StreamFramesTests.swift
run_test "Test history contracts" history-tests Sources/API/HistoryModels.swift Tests/HistoryModelsTests.swift
run_test "Test seller input preservation" seller-input-tests Sources/API/Generated/APIContract.swift Sources/API/Models.swift Sources/Inputs/SellerInputs.swift Tests/SellerInputsTests.swift
run_test "Test bulk measurement reading checks" bulk-measurement-reading-tests Sources/API/Generated/APIContract.swift Sources/API/Models.swift Sources/API/BulkModels.swift Sources/Inputs/SellerInputs.swift Sources/Bulk/BulkListingPlan.swift Tests/BulkMeasurementReadingTests.swift
run_test "Test inventory rules and lossless listing edits" inventory-tests Sources/API/Generated/APIContract.swift Sources/API/Models.swift Sources/API/MarketplaceReadiness.swift Sources/Inventory/InventoryFilters.swift Tests/InventoryTests.swift
run_test "Test inventory favorites" inventory-favorites-tests Sources/API/Generated/APIContract.swift Sources/API/Models.swift Sources/API/MarketplaceReadiness.swift Sources/Inventory/InventoryFilters.swift Tests/InventoryFavoritesTests.swift
run_test "Test thumbnail sizes and cache keys" thumbnail-size-tests Sources/Photos/ThumbnailSize.swift Tests/ThumbnailSizeTests.swift
run_test "Test immutable on-disk read cache" immutable-read-cache-tests Sources/API/ImmutableReadCache.swift Tests/ImmutableReadCacheTests.swift
run_test "Test signed photo URL negotiation and validation" signed-photo-url-tests Sources/API/Generated/APIContract.swift Sources/API/Models.swift Sources/API/SignedPhotoURL.swift Tests/SignedPhotoURLTests.swift
run_test "Test native marketplace forms" native-form-tests Sources/API/Generated/APIContract.swift Sources/API/Models.swift Sources/API/NativeFormModels.swift Sources/API/EbayFormModels.swift Tests/NativeFormTests.swift
run_test "Test eBay form rules, variations and categories" ebay-form-tests Sources/API/Generated/APIContract.swift Sources/API/Models.swift Sources/API/NativeFormModels.swift Sources/API/EbayFormModels.swift Tests/EbayFormTests.swift
run_test "Test marketplace records and eBay totals" marketplace-tests Sources/API/Generated/APIContract.swift Sources/API/Models.swift Sources/Marketplaces/MarketplaceModels.swift Tests/MarketplaceTests.swift
run_test "Test eBay action payloads" ebay-action-tests Sources/API/Generated/APIContract.swift Sources/API/Models.swift Sources/Marketplaces/MarketplaceModels.swift Sources/Marketplaces/EbayActionModels.swift Tests/EbayActionTests.swift
run_test "Test analytics contract and wording" analytics-tests Sources/API/Generated/APIContract.swift Sources/API/Models.swift Sources/Analytics/AnalyticsModels.swift Sources/Analytics/SalesLedgerModels.swift Tests/AnalyticsTests.swift
run_test "Test photo crop arithmetic" crop-tests Sources/API/Generated/APIContract.swift Sources/API/Models.swift Sources/Photos/CropMath.swift Tests/CropMathTests.swift
run_test "Test automation requests" automation-tests Sources/API/Generated/APIContract.swift Sources/API/Models.swift Sources/Automations/AutomationModels.swift Tests/AutomationTests.swift
run_test "Test eBay offers, sharing and offers-to-likers setup" marketplace-automation-tests Sources/API/Generated/APIContract.swift Sources/API/Models.swift Sources/Automations/AutomationModels.swift Tests/MarketplaceAutomationTests.swift
run_test "Test business assistant contract and wording" business-assistant-tests Sources/API/Generated/APIContract.swift Sources/API/Models.swift Sources/API/AssistantModels.swift Sources/Automations/AutomationModels.swift Sources/Assistant/BusinessAssistantModels.swift Tests/BusinessAssistantTests.swift
run_test "Test listing assistant JSON display" assistant-display-tests Sources/Assistant/AssistantDisplay.swift Tests/AssistantDisplayTests.swift
run_test "Test seller email preferences and preview" seller-email-tests Sources/API/Generated/APIContract.swift Sources/API/Models.swift Tests/SellerEmailTests.swift
run_test "Test push notification contracts and routing" push-notification-tests Sources/API/Generated/APIContract.swift Sources/API/Models.swift Sources/Notifications/PushDeepLink.swift Sources/Notifications/PushNotificationPolicy.swift Tests/PushNotificationTests.swift
run_test "Test appearance preference contract" appearance-tests Sources/API/AppearancePreferences.swift Tests/AppearancePreferencesTests.swift
run_test "Test List, Update and Delist rows and confirmations" marketplace-action-tests Sources/API/Generated/APIContract.swift Sources/API/Models.swift Sources/Inventory/InventoryFilters.swift Sources/API/MarketplaceReadiness.swift Sources/API/MarketplaceActionModels.swift Tests/MarketplaceActionsTests.swift
run_test "Test assistant Markdown blocks" markdown-tests Sources/Assistant/MarkdownBlocks.swift Tests/MarkdownBlocksTests.swift
run_test "Test what a streaming answer shows, and how fast" streaming-text-tests Sources/Assistant/StreamingText.swift Tests/StreamingTextTests.swift
run_test "Test sign-in messages" sign-in-tests Sources/Session/SignInMessages.swift Tests/SignInMessagesTests.swift
run_test "Test which failed sign-in renewals sign out" sign-in-renewal-tests Sources/Session/SignInRenewal.swift Tests/SignInRenewalTests.swift
run_test "Test eBay and Etsy sign-in return links" marketplace-sign-in-tests Sources/Session/MarketplaceSignInReturn.swift Tests/MarketplaceSignInReturnTests.swift
run_test "Test marketplace readiness and List everywhere choices" readiness-tests Sources/API/MarketplaceReadiness.swift Tests/MarketplaceReadinessTests.swift

run_test "Test offer activity API dates under non-Latin locales" offer-date-tests Sources/Automations/OfferActivityDates.swift Tests/OfferActivityDatesTests.swift
run_test "Test marketplace inventory sheet rules and Quick Edit invariants" marketplace-sheet-tests Sources/API/Generated/APIContract.swift Sources/API/Models.swift Sources/API/AssistantModels.swift Sources/API/MarketplaceReadiness.swift Sources/API/MarketplaceActionModels.swift Sources/API/NativeFormModels.swift Sources/API/EbayFormModels.swift Sources/Inventory/InventoryFilters.swift Sources/Inventory/MarketplaceSheet.swift Tests/MarketplaceSheetTests.swift
run_test "Test direct marketplace Connections settings presentation" connections-settings-tests Sources/API/Generated/APIContract.swift Sources/API/Models.swift Sources/Marketplaces/MarketplaceModels.swift Sources/Settings/ConnectionsSettingsModels.swift Tests/ConnectionsSettingsTests.swift
run_test "Test Needs Attention snooze, resolve and restore" attention-tests Sources/API/Generated/APIContract.swift Sources/API/Models.swift Sources/Attention/AttentionModels.swift Tests/AttentionTests.swift
run_test "Test Today's summary, goals and badge" today-tests Sources/API/Generated/APIContract.swift Sources/API/Models.swift Sources/Today/TodayModels.swift Tests/TodayTests.swift
run_test "Test Mark as sold and scheduled publishing" sale-schedule-tests Sources/API/Generated/APIContract.swift Sources/API/Models.swift Sources/API/MarketplaceReadiness.swift Sources/Inventory/InventoryFilters.swift Sources/API/SaleAndScheduleModels.swift Tests/SaleAndScheduleTests.swift
run_test "Test the multi-shot camera tray" camera-shots-tests Sources/Photos/CameraShots.swift Tests/CameraShotsTests.swift
run_test "Test opt-in listing formulas decoding" listing-formulas-tests Sources/API/Generated/APIContract.swift Sources/API/Models.swift Tests/ListingFormulasTests.swift
run_test "Test plan and usage terms" plan-settings-tests Sources/API/Generated/APIContract.swift Sources/API/Models.swift Sources/Settings/PlanSettingsModels.swift Tests/PlanSettingsTests.swift
