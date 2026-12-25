#!/bin/bash
# Standalone Swift model checks shared by local and Xcode Cloud builds.
set -euo pipefail
cd "$(dirname "$0")/.."
if [[ -z "${RUNNER_TEMP:-}" ]]; then
  RUNNER_TEMP="$(mktemp -d)"
  trap 'rm -rf "$RUNNER_TEMP"' EXIT
fi

echo "Test option picker search"
xcrun swiftc Sources/Editor/OptionSearch.swift Tests/OptionSearchTests.swift -o "$RUNNER_TEMP/option-tests"
"$RUNNER_TEMP/option-tests"

echo "Test stream framing"
xcrun swiftc Sources/API/StreamFrame.swift Tests/StreamFramesTests.swift -o "$RUNNER_TEMP/stream-tests"
"$RUNNER_TEMP/stream-tests"

echo "Test history contracts"
xcrun swiftc Sources/API/HistoryModels.swift Tests/HistoryModelsTests.swift -o "$RUNNER_TEMP/history-tests"
"$RUNNER_TEMP/history-tests"

echo "Test seller input preservation"
xcrun swiftc Sources/API/Generated/APIContract.swift Sources/API/Models.swift Sources/Inputs/SellerInputs.swift Tests/SellerInputsTests.swift -o "$RUNNER_TEMP/seller-input-tests"
"$RUNNER_TEMP/seller-input-tests"

echo "Test bulk measurement reading checks"
xcrun swiftc Sources/API/Generated/APIContract.swift Sources/API/Models.swift Sources/API/BulkModels.swift Sources/Inputs/SellerInputs.swift Sources/Bulk/BulkListingPlan.swift Tests/BulkMeasurementReadingTests.swift -o "$RUNNER_TEMP/bulk-measurement-reading-tests"
"$RUNNER_TEMP/bulk-measurement-reading-tests"

echo "Test inventory rules and lossless listing edits"
xcrun swiftc Sources/API/Generated/APIContract.swift Sources/API/Models.swift Sources/API/MarketplaceReadiness.swift Sources/Inventory/InventoryFilters.swift Tests/InventoryTests.swift -o "$RUNNER_TEMP/inventory-tests"
"$RUNNER_TEMP/inventory-tests"

echo "Test inventory favorites"
xcrun swiftc Sources/API/Generated/APIContract.swift Sources/API/Models.swift Sources/API/MarketplaceReadiness.swift Sources/Inventory/InventoryFilters.swift Tests/InventoryFavoritesTests.swift -o "$RUNNER_TEMP/inventory-favorites-tests"
"$RUNNER_TEMP/inventory-favorites-tests"

echo "Test thumbnail sizes and cache keys"
xcrun swiftc Sources/Photos/ThumbnailSize.swift Tests/ThumbnailSizeTests.swift -o "$RUNNER_TEMP/thumbnail-size-tests"
"$RUNNER_TEMP/thumbnail-size-tests"

echo "Test immutable on-disk read cache"
xcrun swiftc Sources/API/ImmutableReadCache.swift Tests/ImmutableReadCacheTests.swift -o "$RUNNER_TEMP/immutable-read-cache-tests"
"$RUNNER_TEMP/immutable-read-cache-tests"

echo "Test signed photo URL negotiation and validation"
xcrun swiftc Sources/API/Generated/APIContract.swift Sources/API/Models.swift Sources/API/SignedPhotoURL.swift Tests/SignedPhotoURLTests.swift -o "$RUNNER_TEMP/signed-photo-url-tests"
"$RUNNER_TEMP/signed-photo-url-tests"

echo "Test native marketplace forms"
xcrun swiftc Sources/API/Generated/APIContract.swift Sources/API/Models.swift Sources/API/NativeFormModels.swift Sources/API/EbayFormModels.swift Tests/NativeFormTests.swift -o "$RUNNER_TEMP/native-form-tests"
"$RUNNER_TEMP/native-form-tests"

echo "Test eBay form rules, variations and categories"
xcrun swiftc Sources/API/Generated/APIContract.swift Sources/API/Models.swift Sources/API/NativeFormModels.swift Sources/API/EbayFormModels.swift Tests/EbayFormTests.swift -o "$RUNNER_TEMP/ebay-form-tests"
"$RUNNER_TEMP/ebay-form-tests"

echo "Test marketplace records and eBay totals"
xcrun swiftc Sources/API/Generated/APIContract.swift Sources/API/Models.swift Sources/Marketplaces/MarketplaceModels.swift Tests/MarketplaceTests.swift -o "$RUNNER_TEMP/marketplace-tests"
"$RUNNER_TEMP/marketplace-tests"

echo "Test eBay action payloads"
xcrun swiftc Sources/API/Generated/APIContract.swift Sources/API/Models.swift Sources/Marketplaces/MarketplaceModels.swift Sources/Marketplaces/EbayActionModels.swift Tests/EbayActionTests.swift -o "$RUNNER_TEMP/ebay-action-tests"
"$RUNNER_TEMP/ebay-action-tests"

echo "Test analytics contract and wording"
xcrun swiftc Sources/API/Generated/APIContract.swift Sources/API/Models.swift Sources/Analytics/AnalyticsModels.swift Sources/Analytics/SalesLedgerModels.swift Tests/AnalyticsTests.swift -o "$RUNNER_TEMP/analytics-tests"
"$RUNNER_TEMP/analytics-tests"

echo "Test photo crop arithmetic"
xcrun swiftc Sources/API/Generated/APIContract.swift Sources/API/Models.swift Sources/Photos/CropMath.swift Tests/CropMathTests.swift -o "$RUNNER_TEMP/crop-tests"
"$RUNNER_TEMP/crop-tests"

echo "Test automation requests"
xcrun swiftc Sources/API/Generated/APIContract.swift Sources/API/Models.swift Sources/Automations/AutomationModels.swift Tests/AutomationTests.swift -o "$RUNNER_TEMP/automation-tests"
"$RUNNER_TEMP/automation-tests"

echo "Test eBay offers, sharing and offers-to-likers setup"
xcrun swiftc Sources/API/Generated/APIContract.swift Sources/API/Models.swift Sources/Automations/AutomationModels.swift Tests/MarketplaceAutomationTests.swift -o "$RUNNER_TEMP/marketplace-automation-tests"
"$RUNNER_TEMP/marketplace-automation-tests"

echo "Test business assistant contract and wording"
xcrun swiftc Sources/API/Generated/APIContract.swift Sources/API/Models.swift Sources/API/AssistantModels.swift Sources/Automations/AutomationModels.swift Sources/Assistant/BusinessAssistantModels.swift Tests/BusinessAssistantTests.swift -o "$RUNNER_TEMP/business-assistant-tests"
"$RUNNER_TEMP/business-assistant-tests"

echo "Test listing assistant JSON display"
xcrun swiftc Sources/Assistant/AssistantDisplay.swift Tests/AssistantDisplayTests.swift -o "$RUNNER_TEMP/assistant-display-tests"
"$RUNNER_TEMP/assistant-display-tests"

echo "Test seller email preferences and preview"
xcrun swiftc Sources/API/Generated/APIContract.swift Sources/API/Models.swift Tests/SellerEmailTests.swift -o "$RUNNER_TEMP/seller-email-tests"
"$RUNNER_TEMP/seller-email-tests"

echo "Test push notification contracts and routing"
xcrun swiftc Sources/API/Generated/APIContract.swift Sources/API/Models.swift Sources/Notifications/PushDeepLink.swift Sources/Notifications/PushNotificationPolicy.swift Tests/PushNotificationTests.swift -o "$RUNNER_TEMP/push-notification-tests"
"$RUNNER_TEMP/push-notification-tests"

echo "Test appearance preference contract"
xcrun swiftc Sources/API/AppearancePreferences.swift Tests/AppearancePreferencesTests.swift -o "$RUNNER_TEMP/appearance-tests"
"$RUNNER_TEMP/appearance-tests"

echo "Test List, Update and Delist rows and confirmations"
xcrun swiftc Sources/API/Generated/APIContract.swift Sources/API/Models.swift Sources/Inventory/InventoryFilters.swift Sources/API/MarketplaceReadiness.swift Sources/API/MarketplaceActionModels.swift Tests/MarketplaceActionsTests.swift -o "$RUNNER_TEMP/marketplace-action-tests"
"$RUNNER_TEMP/marketplace-action-tests"

echo "Test assistant Markdown blocks"
xcrun swiftc Sources/Assistant/MarkdownBlocks.swift Tests/MarkdownBlocksTests.swift -o "$RUNNER_TEMP/markdown-tests"
"$RUNNER_TEMP/markdown-tests"

echo "Test what a streaming answer shows, and how fast"
xcrun swiftc Sources/Assistant/StreamingText.swift Tests/StreamingTextTests.swift -o "$RUNNER_TEMP/streaming-text-tests"
"$RUNNER_TEMP/streaming-text-tests"

echo "Test sign-in messages"
xcrun swiftc Sources/Session/SignInMessages.swift Tests/SignInMessagesTests.swift -o "$RUNNER_TEMP/sign-in-tests"
"$RUNNER_TEMP/sign-in-tests"

echo "Test which failed sign-in renewals sign out"
xcrun swiftc Sources/Session/SignInRenewal.swift Tests/SignInRenewalTests.swift -o "$RUNNER_TEMP/sign-in-renewal-tests"
"$RUNNER_TEMP/sign-in-renewal-tests"

echo "Test eBay and Etsy sign-in return links"
xcrun swiftc Sources/Session/MarketplaceSignInReturn.swift Tests/MarketplaceSignInReturnTests.swift -o "$RUNNER_TEMP/marketplace-sign-in-tests"
"$RUNNER_TEMP/marketplace-sign-in-tests"

echo "Test marketplace readiness and List everywhere choices"
xcrun swiftc Sources/API/MarketplaceReadiness.swift Tests/MarketplaceReadinessTests.swift -o "$RUNNER_TEMP/readiness-tests"
"$RUNNER_TEMP/readiness-tests"


echo "Test offer activity API dates under non-Latin locales"
xcrun swiftc Sources/Automations/OfferActivityDates.swift Tests/OfferActivityDatesTests.swift -o "$RUNNER_TEMP/offer-date-tests"
"$RUNNER_TEMP/offer-date-tests"

echo "Test marketplace inventory sheet rules and Quick Edit invariants"
xcrun swiftc Sources/API/Generated/APIContract.swift Sources/API/Models.swift Sources/API/AssistantModels.swift Sources/API/MarketplaceReadiness.swift Sources/API/MarketplaceActionModels.swift Sources/API/NativeFormModels.swift Sources/API/EbayFormModels.swift Sources/Inventory/InventoryFilters.swift Sources/Inventory/MarketplaceSheet.swift Tests/MarketplaceSheetTests.swift -o "$RUNNER_TEMP/marketplace-sheet-tests"
"$RUNNER_TEMP/marketplace-sheet-tests"

echo "Test direct marketplace Connections settings presentation"
xcrun swiftc Sources/API/Generated/APIContract.swift Sources/API/Models.swift Sources/Marketplaces/MarketplaceModels.swift Sources/Settings/ConnectionsSettingsModels.swift Tests/ConnectionsSettingsTests.swift -o "$RUNNER_TEMP/connections-settings-tests"
"$RUNNER_TEMP/connections-settings-tests"

echo "Test Needs Attention snooze, resolve and restore"
xcrun swiftc Sources/API/Generated/APIContract.swift Sources/API/Models.swift Sources/Attention/AttentionModels.swift Tests/AttentionTests.swift -o "$RUNNER_TEMP/attention-tests"
"$RUNNER_TEMP/attention-tests"

echo "Test Today's summary, goals and badge"
xcrun swiftc Sources/API/Generated/APIContract.swift Sources/API/Models.swift Sources/Today/TodayModels.swift Tests/TodayTests.swift -o "$RUNNER_TEMP/today-tests"
"$RUNNER_TEMP/today-tests"

echo "Test Mark as sold and scheduled publishing"
xcrun swiftc Sources/API/Generated/APIContract.swift Sources/API/Models.swift Sources/API/MarketplaceReadiness.swift Sources/Inventory/InventoryFilters.swift Sources/API/SaleAndScheduleModels.swift Tests/SaleAndScheduleTests.swift -o "$RUNNER_TEMP/sale-schedule-tests"
"$RUNNER_TEMP/sale-schedule-tests"

echo "Test the multi-shot camera tray"
xcrun swiftc Sources/Photos/CameraShots.swift Tests/CameraShotsTests.swift -o "$RUNNER_TEMP/camera-shots-tests"
"$RUNNER_TEMP/camera-shots-tests"

echo "Test opt-in listing formulas decoding"
xcrun swiftc Sources/API/Generated/APIContract.swift Sources/API/Models.swift Tests/ListingFormulasTests.swift -o "$RUNNER_TEMP/listing-formulas-tests"
"$RUNNER_TEMP/listing-formulas-tests"

echo "Test plan and usage terms"
xcrun swiftc Sources/API/Generated/APIContract.swift Sources/API/Models.swift Sources/Settings/PlanSettingsModels.swift Tests/PlanSettingsTests.swift -o "$RUNNER_TEMP/plan-settings-tests"
"$RUNNER_TEMP/plan-settings-tests"
