import SwiftUI

/// Where the item is stocked. Shown once the seller has saved a location; the
/// choice saves at once, and the item's listings ship from that ZIP.
struct StockLocationField: View {
    let api: AnteroomAPI
    let listingID: String
    @State private var locations: [StockLocation] = []
    @State private var selection: String?
    @State private var error: String?

    var body: some View {
        Group {
            if !locations.isEmpty {
                WorkspaceField("Stock location") {
                    Picker("Stock location", selection: Binding(get: { selection }, set: { choose($0) })) {
                        Text("Not set").tag(String?.none)
                        ForEach(locations) { location in
                            Text(location.label).tag(Optional(location.id))
                        }
                    }
                    .pickerStyle(.menu)
                    .frame(minHeight: 44)
                    .accessibilityIdentifier("stock-location")
                }
                Text(error ?? "Where the item is. Its listings ship from this ZIP.")
                    .font(.footnote)
                    .foregroundStyle(error == nil ? WorkspaceStyle.mutedText : Color.red)
            }
        }
        .task(id: listingID) { await load() }
    }

    private func load() async {
        do {
            async let saved = api.stockLocations()
            async let item = api.conversation(listingID)
            let (found, conversation) = try await (saved, item)
            locations = found
            selection = found.contains { $0.id == conversation.stockLocationID } ? conversation.stockLocationID : nil
        } catch {
            // The picker stays hidden; the rest of the editor does not depend on it.
        }
    }

    private func choose(_ locationID: String?) {
        let previous = selection
        selection = locationID
        error = nil
        Task {
            do {
                try await api.setStockLocation(listingID, locationID: locationID)
            } catch let failure {
                selection = previous
                error = failure.localizedDescription
            }
        }
    }
}
