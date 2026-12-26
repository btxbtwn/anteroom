import SwiftUI

struct ListingEditorView: View {
    @Environment(\.scenePhase) private var scenePhase
    @Environment(LiveChanges.self) private var live: LiveChanges?
    @Environment(\.dismiss) private var dismiss
    @State private var model: ListingEditorModel
    @State private var confirmDiscard = false
    /// The open assistant and how it opened. An item, not a flag: a sheet
    /// shown from a flag can be built with the values from before the tap.
    @State private var assistant: AssistantOpening?
    /// An Ask chat from the marketplaces sheet, opened in the assistant once that sheet closes.
    @State private var assistantPrompt: String?
    @State private var showingHistory = false
    @State private var showingTemplates = false
    @State private var showingDraftRecovery = false
    @State private var showingListEverywhere = false
    @State private var marketplaceRefresh = 0
    @State private var showingMarketplaces = false
    @State private var tab = "general"
    @State private var confirmGenerate = false
    private var photoCount: Int { model.photos.count }
    private var photosUploading: Bool { PhotoUploadTracker.shared.isUploading(model.listingID) }
    /// A field to scroll to once its tab is on screen.
    @State private var focusPath: String?
    @State private var saves = 0
    @State private var saveFailures = 0
    /// The live-change count when this editor opened, or when it last reloaded for one.
    @State private var seenLiveChanges: Int?
    private let onSaved: () -> Void
    private let onLeave: (Bool) -> Void

    init(api: AnteroomAPI, listing: ConversationSummary, initialTab: String = "general",
         onLeave: @escaping (Bool) -> Void = { _ in }, onSaved: @escaping () -> Void) {
        _model = State(initialValue: ListingEditorModel(api: api, listing: listing))
        _tab = State(initialValue: initialTab)
        self.onSaved = onSaved
        self.onLeave = onLeave
    }

    var body: some View {
        editor
            .alert("Unsaved changes", isPresented: draftNoticeShown) {
                if model.recoveryDraft != nil {
                    Button("Review kept edits") { showingDraftRecovery = true }
                    Button("Later", role: .cancel) {}
                } else {
                    Button("OK", role: .cancel) {}
                }
            } message: {
                Text(model.draftNotice ?? "")
            }
            .sensoryFeedback(.success, trigger: saves)
            .sensoryFeedback(.error, trigger: saveFailures)
            // iOS may end the app in the background; keep unsaved edits until it reopens.
            .onChange(of: scenePhase) { _, phase in
                if phase == .background { model.stashEdits() }
            }
            // The editor also closes without Save or Discard: on iPad when the
            // seller opens another listing or the window changes size, and on
            // either device when they switch tabs. Keep the edits until it reopens.
            .onDisappear {
                model.stashEdits()
                onLeave(model.hasChanges)
            }
            .sheet(isPresented: $showingDraftRecovery) {
                if let draft = model.recoveryDraft {
                    DraftRecoveryView(current: model.form, draft: draft,
                                      recovered: model.recoveredForm(draft), useKeptCopy: {
                        model.recoverKeptDraft()
                        showingDraftRecovery = false
                    }, discardKeptCopy: {
                        model.discardKeptDraft()
                        showingDraftRecovery = false
                    }, nextKeptCopy: model.recoveryDrafts.count > 1 ? { model.nextKeptDraft() } : nil,
                                      canUseKeptCopy: model.canRecoverKeptDraft)
                }
            }
    }

    private var editor: some View {
        @Bindable var model = model
        return ScrollViewReader { proxy in
        ScrollView {
            VStack(alignment: .leading, spacing: 16) {
                if let publishAt = model.scheduledPublishAt {
                    ScheduledDraftLabel(publishAt: publishAt)
                }
                if model.recoveryDraft != nil {
                    WorkspaceSection("Kept unsaved edits") {
                        Text(model.recoveryDrafts.count == 1
                             ? "An earlier copy of your edits is still on this phone."
                             : "\(model.recoveryDrafts.count) earlier copies of your edits are still on this phone.")
                        Button("Review kept edits") { showingDraftRecovery = true }
                    }
                }
                if let loadError = model.loadError {
                    WorkspaceSection("Couldn't load listing") {
                        Text("Your saved details weren't changed. Try again in a moment.")
                        Text(loadError).font(.footnote).foregroundStyle(WorkspaceStyle.destructive)
                        Button("Try again") { Task { await model.load() } }
                    }
                }
                // A listing that never loaded has no details to show; blank fields would read as lost ones.
                if model.hasLoaded || model.loadError == nil {
                    HStack(spacing: 8) {
                        formMenu
                        Spacer()
                        // Nothing to report until the seller changes something.
                        if let saveStatus {
                            Text(saveStatus).font(.caption).foregroundStyle(WorkspaceStyle.mutedText)
                        }
                    }
                    .font(.subheadline)
                    .padding(.horizontal, 4)

                    if tab == "general" {
                        ListingInspectorSection("Photos") {
                            PhotoStrip(api: model.api, listingID: model.listingID, photos: $model.photos,
                                       loaded: model.photosLoaded,
                                       cover: model.coverPhotoID.map { (id: $0, version: model.coverPhotoVersion) },
                                       canAdd: model.isDraft)
                            if model.isDraft && photoCount > 0 && model.needsGenerating && model.hasLoaded {
                                generateButton
                            }
                        }
                        GeneralListingFields(form: $model.form, options: model.options, api: model.api, listingID: model.listingID, focusPath: focusPath)
                    } else {
                        MarketplaceActionBar(editor: model, marketplace: tab, onFill: fill,
                                             onManage: { showingMarketplaces = true }, onChange: onSaved)
                            .id("\(tab)-\(model.revisionID ?? "")-\(marketplaceRefresh)")
                        MarketplaceFormView(model: model, marketplace: tab)
                    }
                }
            }
            .padding(16)
        }
        .onChange(of: focusPath) { _, path in
            guard let path else { return }
            Task {
                // Let the tab's rows draw before scrolling to one.
                try? await Task.sleep(for: .milliseconds(350))
                withAnimation { proxy.scrollTo(FieldAnchor.id(path), anchor: .center) }
                focusPath = nil
            }
        }
        }
        // Room below the last field, clear of the tab bar.
        .contentMargins(.bottom, 32, for: .scrollContent)
        .background(WorkspaceStyle.background)
        .toolbarBackground(WorkspaceStyle.background, for: .navigationBar)
        .toolbarBackground(.visible, for: .navigationBar)
        .scrollDismissesKeyboard(.interactively)
        .disabled(model.isLoading && model.loadError == nil)
        .overlay { if model.isLoading { ProgressView() } }
        .navigationTitle(model.title.isEmpty ? "Listing" : model.title)
        .navigationBarTitleDisplayMode(.inline)
        .navigationBarBackButtonHidden(model.hasChanges)
        .toolbar {
            if model.hasChanges {
                ToolbarItem(placement: .topBarLeading) {
                    Button("Cancel") { confirmDiscard = true }
                }
            }
            ToolbarItem(placement: .topBarTrailing) {
                Button(model.favorite ? "Remove from favorites" : "Add to favorites",
                       systemImage: model.favorite ? "star.fill" : "star") {
                    Task { await model.setFavorite(!model.favorite) }
                }
                .frame(minWidth: 44, minHeight: 44)
                .accessibilityAddTraits(model.favorite ? .isSelected : [])
                .disabled(!model.hasLoaded)
            }
            ToolbarItem(placement: .topBarTrailing) {
                Menu("Listing actions", systemImage: "ellipsis.circle") {
                    Button("Listing assistant", systemImage: "sparkles") { afterSaving { assistant = AssistantOpening() } }
                    Button("Listing history", systemImage: "clock.arrow.circlepath") { afterSaving { showingHistory = true } }
                    Button("Listing templates", systemImage: "rectangle.stack") { afterSaving { showingTemplates = true } }
                    Divider()
                    Button("List everywhere…", systemImage: "paperplane") { afterSaving { showingListEverywhere = true } }
                        .disabled(!model.choices.contains(where: \.selectable))
                    Button("Manage marketplaces", systemImage: "storefront") { afterSaving { showingMarketplaces = true } }
                }
                .frame(minWidth: 44, minHeight: 44)
                .disabled(model.isLoading || model.isSaving || model.loadError != nil)
                .accessibilityHint(model.hasChanges ? "Saves your changes, then opens what you choose" : "")
            }
            ToolbarItem(placement: .topBarTrailing) {
                if model.isSaving {
                    ProgressView()
                } else {
                    Button("Save") { save() }
                        .fontWeight(.semibold)
                        .workspaceProminentButton()
                        .disabled(!model.hasChanges || model.isSaving)
                }
            }
            ToolbarItemGroup(placement: .keyboard) {
                Spacer()
                Button("Done") { hideKeyboard() }
            }
        }
        .confirmationDialog("Discard your changes?", isPresented: $confirmDiscard, titleVisibility: .visible) {
            Button("Discard changes", role: .destructive) {
                // On iPad the editor is the detail column's root, where dismiss does nothing.
                model.discardChanges()
                dismiss()
            }
        }
        .confirmationDialog("Replace this listing's title?", isPresented: $confirmGenerate, titleVisibility: .visible) {
            Button("Generate listing") { startGenerating() }
            Button("Cancel", role: .cancel) {}
        } message: {
            Text("Generating writes a new title, description and item details from your photos. Your photos, notes and measurements stay. The result is saved as a draft.")
        }
        .alert("Couldn't save", isPresented: saveErrorShown) {
            Button("OK", role: .cancel) {}
        } message: {
            Text(model.saveError ?? "")
        }
        .alert("Changed on another device", isPresented: $model.hasConflict) {
            Button("Reload", role: .destructive) {
                model.forgetStash()
                Task { await model.load() }
            }
            Button("Keep editing", role: .cancel) {}
        } message: {
            Text("Reloading shows the latest version and drops your edits here.")
        }
        .sheet(item: $assistant, onDismiss: {
            Task {
                guard !model.hasChanges else { return }
                await model.load()
                if model.loadError == nil { onSaved() }
            }
        }) { opening in
            ListingAssistantView(api: model.api, listingID: model.listingID, photoCount: photoCount,
                                 hasCopy: model.hasCopy, scheduledPublishAt: model.scheduledPublishAt,
                                 generate: opening.generate, text: opening.text) { assistant = nil }
        }
        .sheet(isPresented: $showingHistory, onDismiss: {
            Task {
                guard !model.hasChanges else { return }
                await model.load()
                if model.loadError == nil { onSaved() }
            }
        }) {
            ListingHistoryView(api: model.api, listingID: model.listingID)
        }
        .sheet(isPresented: $showingMarketplaces, onDismiss: {
            marketplaceRefresh += 1
            // Listing, updating, delisting, a sale or a schedule change the tabs'
            // readiness, the status and schedule shown here, and the inventory row.
            Task {
                if !model.hasChanges { await model.load() }
                await model.loadReadiness()
            }
            onSaved()
            if let prompt = assistantPrompt {
                assistantPrompt = nil
                assistant = AssistantOpening(text: prompt)
            }
        }) {
            MarketplaceActionsView(api: model.api, listingID: model.listingID,
                                   revisionID: model.revisionID, title: model.title, ebayPromotion: model.ebayAdRate,
                                   isDraft: model.isDraft, hasUnsavedChanges: model.hasChanges) { prompt in
                assistantPrompt = prompt
                showingMarketplaces = false
            }
        }
        .sheet(isPresented: $showingListEverywhere, onDismiss: {
            marketplaceRefresh += 1
            onSaved()
        }) {
            ListEverywhereSheet(model: model) { marketplace, field in
                showingListEverywhere = false
                tab = marketplace
                focusPath = field
            }
        }
        .sheet(isPresented: $showingTemplates) {
            ListingTemplatesSheet(api: model.api, listingID: model.listingID) {
                Task {
                    await model.load()
                    onSaved()
                }
            }
        }
        .task {
            if !model.hasLoaded { await model.load() }
        }
        // Pick up changes from other devices, but never over unsaved edits.
        .onChange(of: scenePhase) { _, phase in
            if phase == .active && !model.hasChanges && !model.isSaving && !model.isLoading { Task { await model.load() } }
        }
        // Edits from another device show up live, unless this one has unsaved
        // changes. The count when the editor opens is already in the first load.
        .task(id: live?.listings) {
            let count = live?.listings ?? 0
            guard let seen = seenLiveChanges else { return seenLiveChanges = count }
            guard count != seen else { return }
            seenLiveChanges = count
            try? await Task.sleep(for: .milliseconds(1500))
            if !Task.isCancelled && !model.hasChanges && !model.isSaving && !model.isLoading { await model.load() }
        }
    }

    /// General and each marketplace form. Each marketplace says its state in
    /// words under its name, so the icons never need a legend.
    private var formMenu: some View {
        Menu {
            tabButton("general", name: "General", status: nil, symbol: "square.and.pencil")
            Section("Marketplaces") {
                ForEach(model.marketplaceTabs, id: \.self) { marketplace in
                    let choice = model.choice(marketplace)
                    tabButton(marketplace, name: Marketplaces.name(marketplace),
                              status: status(choice),
                              symbol: choice?.symbol)
                }
            }
        } label: {
            HStack(spacing: 6) {
                Text(formName).fontWeight(.semibold)
                    .lineLimit(1)
                if let choice = model.choice(tab) { ReadinessChip(choice: choice) }
                Image(systemName: "chevron.down").font(.caption)
            }
            .padding(.horizontal, 12).frame(minHeight: 44)
            .background(WorkspaceStyle.surface, in: RoundedRectangle(cornerRadius: 8))
            .overlay(RoundedRectangle(cornerRadius: 8).stroke(WorkspaceStyle.border, lineWidth: 1))
        }
        .disabled(model.marketplaceTabs.isEmpty)
        .accessibilityLabel("Form, \(formName)\(status(model.choice(tab)).map { ", \($0)" } ?? "")")
    }

    private func status(_ choice: ListChoice?) -> String? {
        guard let choice else { return nil }
        return choice.detail.map { "\(choice.label): \($0)" } ?? choice.label
    }

    private var formName: String { tab == "general" ? "General" : Marketplaces.name(tab) }

    /// "Unsaved changes" while editing, otherwise nothing: a disabled Save
    /// already says everything is saved, so a "Saved" label only repeated it.
    private var saveStatus: String? {
        if model.isLoading && model.hasLoaded { return nil }
        if model.loadError != nil && model.hasLoaded { return "Not loaded" }
        return model.hasChanges ? "Unsaved changes" : nil
    }

    /// Generate listing under the photos of a draft with photos and no description
    /// yet. It asks first only when a saved title would be replaced.
    private var generateButton: some View {
        VStack(alignment: .leading, spacing: 6) {
            Button {
                afterSaving { if model.hasCopy { confirmGenerate = true } else { startGenerating() } }
            } label: {
                Label("Generate listing", systemImage: "sparkles")
                    .fontWeight(.semibold)
                    .frame(maxWidth: .infinity, minHeight: 44)
            }
            .workspaceProminentButton()
            .disabled(photosUploading || model.isSaving)
            .accessibilityIdentifier("generate-listing")
            Text(photosUploading ? "Wait for your photos to finish uploading."
                 : model.hasChanges ? "Saves your changes, then writes the title, description and item details from your photos."
                 : "Writes the title, description and item details from your photos. You review them before anything is listed.")
                .font(.footnote).foregroundStyle(WorkspaceStyle.mutedText)
        }
    }

    private func startGenerating() {
        assistant = AssistantOpening(generate: true)
    }

    private func tabButton(_ id: String, name: String, status: String?, symbol: String?) -> some View {
        Button {
            tab = id
        } label: {
            Text(name)
            if let status { Text(status) }
            Image(systemName: tab == id ? "checkmark" : symbol ?? "circle.dashed")
        }
        .accessibilityAddTraits(tab == id ? .isSelected : [])
    }

    /// Shows a field a marketplace still needs: on this tab when its form has
    /// it, else on General, where the shared fields live.
    private func fill(_ path: String) {
        if tab != "general", model.forms[tab]?.fields.contains(where: { $0.path == path }) != true,
           FieldAnchor.general.contains(path) {
            tab = "general"
        }
        focusPath = path
    }

    private var draftNoticeShown: Binding<Bool> {
        Binding(get: { model.draftNotice != nil }, set: { if !$0 { model.draftNotice = nil } })
    }

    private var saveErrorShown: Binding<Bool> {
        Binding(get: { model.saveError != nil }, set: { if !$0 { model.saveError = nil } })
    }

    /// The assistant, history and marketplaces work on the saved listing, so
    /// unsaved edits are saved first, with the same stale-edit check as Save.
    /// A refused or conflicting save shows its alert and opens nothing.
    private func afterSaving(_ open: @escaping () -> Void) {
        guard model.hasChanges else { return open() }
        hideKeyboard()
        Task {
            guard !model.isSaving else { return }
            if await model.save() {
                saves += 1
                onSaved()
                open()
            } else {
                saveFailures += 1
            }
        }
    }

    private func save() {
        hideKeyboard()
        Task {
            if await model.save() {
                saves += 1
                onSaved()
            } else {
                saveFailures += 1
            }
        }
    }

    private func hideKeyboard() {
        UIApplication.shared.sendAction(#selector(UIResponder.resignFirstResponder), to: nil, from: nil, for: nil)
    }
}

/// A labeled text field. The label sits above the box, so the placeholder
/// gives an example rather than repeating the label.
struct TextRow: View {
    let label: String
    @Binding var text: String
    var placeholder = ""

    init(_ label: String, text: Binding<String>, placeholder: String = "") {
        self.label = label
        _text = text
        self.placeholder = placeholder
    }

    var body: some View {
        WorkspaceField(label) {
            TextField(placeholder, text: $text, axis: .vertical).lineLimit(1...4)
        }
    }
}

struct NumberField: View {
    let label: String
    @Binding var text: String
    var prefix: String?
    /// Words, not a "0" that reads as a value already entered.
    var placeholder = ""

    init(_ label: String, text: Binding<String>, prefix: String? = nil, placeholder: String = "") {
        self.label = label
        _text = text
        self.prefix = prefix
        self.placeholder = placeholder
    }

    var body: some View {
        WorkspaceField(label) {
            HStack(spacing: 2) {
                if let prefix, !text.isEmpty {
                    Text(prefix).foregroundStyle(.secondary)
                }
                TextField(placeholder, text: $text)
                    .accessibilityLabel(label)
                    .keyboardType(.decimalPad)
            }
        }
    }
}

/// How the listing assistant opens: plainly, generating straight away, or
/// with an Ask chat prompt in the composer.
struct AssistantOpening: Identifiable {
    let id = UUID()
    var generate = false
    var text = ""
}
