import SwiftUI

/// The General dropdown lists the desktop editor offers (the skill's reference
/// lists from `/api/catalog/dropdown-options`), keyed by listing field.
struct GeneralOptions: Equatable, Sendable {
    var condition: [String] = []
    var primaryColor: [String] = []
    var secondaryColor: [String] = []
    var size: [String] = []

    /// The API's `forms.vendoo` (General) list names size `usSize`; the listing calls it `size`.
    init(vendoo: [String: [String]]) {
        condition = vendoo["condition"] ?? []
        primaryColor = vendoo["primaryColor"] ?? []
        secondaryColor = vendoo["secondaryColor"] ?? []
        size = vendoo["usSize"] ?? vendoo["size"] ?? []
    }

    init() {}
}

/// A field that picks one value from a list in a searchable sheet, like the
/// desktop's SearchableSelect. Without a list it stays a text field, so a
/// missing catalog never blocks editing.
struct OptionField: View {
    let label: String
    @Binding var value: String
    let options: [String]
    @State private var picking = false

    init(_ label: String, value: Binding<String>, options: [String]) {
        self.label = label
        _value = value
        self.options = options
    }

    var body: some View {
        if options.isEmpty {
            TextRow(label, text: $value)
        } else {
            WorkspaceField(label) {
                Button { picking = true } label: {
                    HStack {
                        Text(value.isEmpty ? "Select" : value)
                            .foregroundStyle(value.isEmpty ? .secondary : .primary)
                            .multilineTextAlignment(.leading)
                        Spacer(minLength: 8)
                        Image(systemName: "chevron.up.chevron.down").font(.caption).foregroundStyle(.secondary)
                    }
                    .frame(minHeight: 22)
                    .contentShape(Rectangle())
                }
                .buttonStyle(.plain)
                .accessibilityValue(value.isEmpty ? "Not set" : value)
                .accessibilityHint("Choose \(label.lowercased())")
            }
            .sheet(isPresented: $picking) {
                OptionPickerSheet(title: label, value: $value, options: options)
            }
        }
    }
}

struct OptionPickerSheet: View {
    let title: String
    @Binding var value: String
    let options: [String]
    @Environment(\.dismiss) private var dismiss
    @State private var search = ""
    @State private var index: OptionIndex?

    var body: some View {
        NavigationStack {
            List {
                if let index {
                    if !value.isEmpty, !index.contains(value), search.isEmpty {
                        Section("Current") { row(value) }
                            .listRowBackground(WorkspaceStyle.surface)
                    }
                    OptionRows(index: index, search: search, row: row)
                }
            }
            .workspaceGroupedList()
            .task(id: options) {
                index = nil
                let built = await OptionIndex.build(options)
                if !Task.isCancelled { index = built }
            }
            .searchable(text: $search, placement: .navigationBarDrawer(displayMode: .always), prompt: "Search")
            .navigationTitle(title)
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .cancellationAction) { Button("Cancel") { dismiss() } }
                if !value.isEmpty {
                    ToolbarItem(placement: .destructiveAction) {
                        Button("Clear") {
                            value = ""
                            dismiss()
                        }
                    }
                }
            }
        }
        .presentationDetents([.medium, .large])
    }

    private func row(_ option: String) -> some View {
        Button {
            value = option
            dismiss()
        } label: {
            HStack {
                Text(option).foregroundStyle(.primary)
                Spacer()
                if option == value { Image(systemName: "checkmark").foregroundStyle(WorkspaceStyle.accent) }
            }
            .frame(minHeight: 32)
            .contentShape(Rectangle())
        }
        .accessibilityAddTraits(option == value ? .isSelected : [])
    }
}

/// Keep list diffing bounded even when an empty search matches every brand.
struct OptionRows<Row: View>: View {
    let index: OptionIndex
    let search: String
    var showEmpty = true
    let row: (String) -> Row

    @State private var limit = 100
    @State private var page: OptionPage?
    @State private var completedSearch: String?

    var body: some View {
        Section {
            if completedSearch == search, let page {
                ForEach(page.rows, id: \.self) { row($0) }
                if page.more { Button("Show more") { limit += 100 } }
                if showEmpty && page.rows.isEmpty { ContentUnavailableView.search(text: search) }
            } else {
                ProgressView()
            }
        }
        .listRowBackground(WorkspaceStyle.surface)
        .task(id: Request(search: search, limit: limit)) {
            let fresh = completedSearch != search
            if fresh && limit != 100 {
                limit = 100
                return
            }
            guard let result = try? await index.matches(search, limit: limit, debounce: fresh),
                  !Task.isCancelled else { return }
            page = result
            completedSearch = search
        }
    }

    private struct Request: Equatable {
        let search: String
        let limit: Int
    }
}
