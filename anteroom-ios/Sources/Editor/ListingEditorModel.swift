import Foundation
import Observation

/// Editable copy of one listing in any state, through the same listing
/// contract the desktop and web workspace use. Numbers are edited as text and
/// checked on save so a half-typed price never silently becomes empty.
@MainActor
@Observable
final class ListingEditorModel {
    struct Form: Equatable, Codable {
        var sellerInputs = SellerInputs()
        var fields = GeneralFields()
        var price = ""
        var cost = ""
        var quantity = ""
        var weightLb = ""
        var weightOz = ""
        var labels = ""

        enum CodingKeys: String, CodingKey {
            case sellerInputs, fields, price, cost, quantity, weightLb, weightOz, labels
        }

        init() {}

        /// Unsaved edits kept on the phone before Weight (lb) was added have no
        /// `weightLb`; they still open, and `EditorDraft` restores them with the saved pounds.
        init(from decoder: Decoder) throws {
            let values = try decoder.container(keyedBy: CodingKeys.self)
            sellerInputs = try values.decode(SellerInputs.self, forKey: .sellerInputs)
            fields = try values.decode(GeneralFields.self, forKey: .fields)
            price = try values.decode(String.self, forKey: .price)
            cost = try values.decode(String.self, forKey: .cost)
            quantity = try values.decode(String.self, forKey: .quantity)
            weightLb = try values.decodeIfPresent(String.self, forKey: .weightLb) ?? ""
            weightOz = try values.decode(String.self, forKey: .weightOz)
            labels = try values.decode(String.self, forKey: .labels)
        }
    }

    let api: AnteroomAPI
    let listingID: String
    private(set) var status: String
    private(set) var scheduledPublishAt: Date?
    /// Starred by the seller. Saved on its own, apart from the form: it is not an edit.
    private(set) var favorite: Bool
    /// The latest star write; the next one waits for it.
    @ObservationIgnored private var favoriteWrite: Task<Void, Error>?
    private(set) var options = GeneralOptions()
    private(set) var marketplaceTabs: [String] = []
    var form = Form()
    private var saved = Form()
    /// The full listing as loaded; edits are written into it, never rebuilt.
    private var document: [String: JSONValue] = [:]
    var ebayAdRate: String? { SellerConfirmationRequest.ebayPromotion(in: document) }
    /// The saved version, which List and Update send.
    private(set) var revisionID: String?
    /// Marketplace tab edits by listing path, written into the listing on Save.
    private(set) var pending: [String: JSONValue] = [:]
    /// Each marketplace tab's form. A form stays while a newer one loads.
    private(set) var forms: [String: NativeForm] = [:]
    private(set) var formErrors: [String: String] = [:]
    /// Marketplaces whose saved fields are being rebuilt by form/refresh.
    private(set) var reloadingForms: Set<String> = []
    /// A Reload fields refusal or a refreshed-form read failure, per marketplace.
    private(set) var formReloadErrors: [String: String] = [:]
    /// Form downloads in flight, owned here so switching tabs never cancels one.
    @ObservationIgnored private var formLoads: [String: FormLoad] = [:]
    /// The item's photos, from the same read as the listing.
    var photos: [ListingPhoto] = []
    private(set) var photosLoaded = false
    /// The inventory row's cover, shown while the photos load.
    let coverPhotoID: String?
    let coverPhotoVersion: String?
    private(set) var isLoading = true
    private(set) var isSaving = false
    private(set) var loadError: String?
    /// False until the saved listing has been read once. Before that the form
    /// holds placeholders, not the seller's details, so it is neither shown nor saved.
    private(set) var hasLoaded = false
    var saveError: String?
    var hasConflict = false
    /// Said once after opening: unsaved edits kept from last time came back, or were dropped.
    var draftNotice: String?
    private(set) var recoveryDrafts: [EditorDraft] = []
    var recoveryDraft: EditorDraft? { recoveryDrafts.first }
    var canRecoverKeptDraft: Bool { hasLoaded && !isLoading && !isSaving }
    private var activeRecoveredDraft: EditorDraft?
    private var checkedStash = false
    /// Each marketplace tab's state for the saved listing: ready, fields missing, listed or sold.
    private(set) var choices: [ListChoice] = []

    init(api: AnteroomAPI, listing: ConversationSummary) {
        self.api = api
        listingID = listing.id
        status = listing.status.isEmpty ? "draft" : listing.status
        scheduledPublishAt = ServerDate.parse(listing.scheduledPublishAt)
        favorite = listing.favorite
        coverPhotoID = listing.coverPhotoID
        coverPhotoVersion = listing.coverPhotoVersion
        form.fields.title = listing.title ?? ""
        saved = form
    }

    /// The star changes at once and goes back if the server refuses it. Writes
    /// go out one after another, so the last tap is what is saved.
    func setFavorite(_ on: Bool) async {
        favorite = on
        let previous = favoriteWrite
        let write = Task {
            _ = try? await previous?.value
            _ = try await api.setFavorite(listingID, favorite: on)
        }
        favoriteWrite = write
        do {
            try await write.value
        } catch {
            // A newer tap is on its way and decides the star.
            guard favoriteWrite == write else { return }
            favorite = !on
            saveError = (on ? "Could not add to favorites. " : "Could not remove from favorites. ") + error.localizedDescription
        }
    }

    var hasChanges: Bool { hasLoaded && !isLoading && (form != saved || !pending.isEmpty) }
    var isDraft: Bool { status == "draft" }
    var title: String { form.fields.title }
    /// The saved listing has copy that generating would replace: a description,
    /// or a title other than the placeholder a new draft starts with. Before
    /// anything is saved the server fills the title with the draft's name,
    /// which is not copy.
    var hasCopy: Bool {
        Self.hasCopy(title: document["title"]?.text ?? "", description: document["description"]?.text ?? "", revisionID: revisionID)
    }
    /// No description yet: the editor offers Generate listing.
    var needsGenerating: Bool { (document["description"]?.text ?? "").trimmingCharacters(in: .whitespacesAndNewlines).isEmpty }

    nonisolated static func hasCopy(title: String, description: String, revisionID: String?) -> Bool {
        guard revisionID != nil else { return false }
        let title = title.trimmingCharacters(in: .whitespacesAndNewlines)
        return !description.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty
            || !(title.isEmpty || title == "New Listing")
    }

    /// Reads the listing, its notes and photos in one request. The General
    /// lists and the marketplace tabs load beside it and never hold the editor
    /// up; once both are in, every tab's form starts loading.
    func load() async {
        isLoading = true
        defer { isLoading = false }
        let lookups = Task { await loadLookups() }
        do {
            let screen = try await api.listingScreen(listingID)
            let revisionChanged = hasLoaded && screen.listing.currentRevisionID != revisionID
            apply(screen)
            isLoading = false
            await lookups.value
            Task { await loadReadiness() }
            prefetchForms(refresh: revisionChanged)
        } catch {
            loadError = error.localizedDescription
        }
    }

    private func apply(_ screen: ListingScreen) {
        // A reload did not save the chosen values. Return that copy to recovery.
        if let draft = activeRecoveredDraft {
            if !recoveryDrafts.contains(draft) { recoveryDrafts.append(draft) }
            activeRecoveredDraft = nil
            draftNotice = "Your earlier unsaved edits are still kept on this phone. Review each kept copy before choosing what to keep."
        }
        status = screen.conversation.status
        scheduledPublishAt = ServerDate.parse(screen.conversation.scheduledPublishAt)
        favorite = screen.conversation.favorite
        document = screen.listing.listing
        revisionID = screen.listing.currentRevisionID
        pending = [:]
        var next = Self.form(from: document)
        if next.fields.title.isEmpty { next.fields.title = screen.conversation.title ?? "" }
        next.sellerInputs = SellerInputs(notes: screen.conversation.notes)
        form = next
        saved = next
        photos = screen.photos
        photosLoaded = true
        hasLoaded = true
        loadError = nil
        formReloadErrors.removeAll()
        if !checkedStash {
            checkedStash = true
            restoreStash()
        }
    }

    /// The General dropdown lists and the marketplace tabs, asked at once. The
    /// API keeps both, so a second listing opens without asking again.
    private func loadLookups() async {
        async let listsRead = try? api.generalOptions()
        async let formsRead = try? api.runtime().marketplaceForms
        async let chosenRead = try? api.selectedMarketplaces()
        // Without the lists the fields stay editable as text.
        if let lists = await listsRead, lists != options { options = lists }
        // Settings → Where you list decides which forms show, as on the web.
        if marketplaceTabs.isEmpty, let tabs = await formsRead {
            let selected = await chosenRead.map(Set.init)
            marketplaceTabs = selected.map { picked in tabs.filter(picked.contains) } ?? tabs
        }
    }

    // MARK: Unsaved edits kept on the phone

    /// Keeps unsaved edits on the device while the app is in the background,
    /// where iOS may end it, or while the editor is closed. Save, Discard and
    /// sign-out remove them.
    @discardableResult
    func stashEdits() -> Bool {
        // Keep current work separately from the unresolved copy.
        guard hasLoaded, !isLoading, !isSaving else { return false }
        guard hasChanges else {
            if let current = EditorDraftStore.load(listingID),
               !recoveryDrafts.contains(current), current != activeRecoveredDraft {
                EditorDraftStore.remove(listingID)
            }
            return false
        }
        guard persistRecoveryCopies() else { return false }
        return EditorDraftStore.save(EditorDraft(listingID: listingID, revisionID: revisionID, baselineInputs: saved.sellerInputs,
                                                form: form, pending: pending, savedAt: Date(), baselineForm: saved,
                                                recoveredCopySavedAt: activeRecoveredDraft?.savedAt))
    }

    func forgetStash() {
        guard persistRecoveryCopies() else { return }
        EditorDraftStore.remove(listingID)
        if let draft = activeRecoveredDraft, EditorDraftStore.removeRecovery(draft) {
            activeRecoveredDraft = nil
        }
    }

    private func persistRecoveryCopies() -> Bool {
        for draft in recoveryDrafts + [activeRecoveredDraft].compactMap({ $0 }) {
            if !EditorDraftStore.keepForRecovery(draft) { return false }
        }
        return true
    }

    func nextKeptDraft() {
        guard recoveryDrafts.count > 1 else { return }
        recoveryDrafts.append(recoveryDrafts.removeFirst())
    }

    /// The form Use kept copy applies for `draft`: the kept edits on top of the saved listing.
    func recoveredForm(_ draft: EditorDraft) -> Form {
        draft.recoveredForm(onto: saved)
    }

    /// Explicit local recovery only; the seller still reviews and saves the editor.
    func recoverKeptDraft() {
        guard canRecoverKeptDraft, let draft = recoveryDraft else { return }
        form = recoveredForm(draft)
        pending = draft.pending
        recoveryDrafts.removeFirst()
        if let previous = activeRecoveredDraft { recoveryDrafts.append(previous) }
        activeRecoveredDraft = draft
        draftNotice = nil
        stashEdits()
    }

    func discardKeptDraft() {
        guard let draft = recoveryDraft, EditorDraftStore.removeRecovery(draft) else { return }
        if EditorDraftStore.load(listingID) == draft {
            EditorDraftStore.remove(listingID)
        }
        recoveryDrafts.removeFirst()
        draftNotice = nil
        stashEdits()
    }

    /// Puts the form back to what is saved and drops any kept copy.
    func discardChanges() {
        form = saved
        pending = [:]
        forgetStash()
    }

    /// Safe copies restore automatically; conflicts stay on disk for an explicit choice.
    private func restoreStash() {
        recoveryDrafts = EditorDraftStore.recoveryCopies(listingID) ?? []
        guard let draft = EditorDraftStore.load(listingID) else {
            if recoveryDraft != nil { draftNotice = "Your earlier unsaved edits are still kept on this phone. Review the kept copy before choosing what to keep." }
            return
        }
        let when = draft.savedAt.formatted(date: .abbreviated, time: .shortened)
        if !recoveryDrafts.contains(draft), draft.restores(revisionID: revisionID, inputs: saved.sellerInputs, currentForm: saved) {
            form = draft.recoveredForm(onto: saved)
            pending = draft.pending
            if let chosenAt = draft.recoveredCopySavedAt {
                let matches = recoveryDrafts.filter { $0.savedAt == chosenAt }
                // Ambiguous references keep every copy rather than consuming the wrong one.
                if matches.count == 1, let chosen = matches.first {
                    activeRecoveredDraft = chosen
                    recoveryDrafts.removeAll { $0 == chosen }
                }
            }
            draftNotice = "Your unsaved changes from \(when) are back. Save to keep them."
        } else {
            if !recoveryDrafts.contains(draft) {
                recoveryDrafts.append(draft)
                EditorDraftStore.keepForRecovery(draft)
            }
            draftNotice = "Your unsaved changes from \(when) are still kept on this phone. They couldn't be safely restored. Compare the kept copy with the current details before choosing what to keep."
        }
        if recoveryDraft != nil {
            draftNotice = "Your earlier unsaved edits are still kept on this phone. Review each kept copy before choosing what to keep."
        }
    }

    // MARK: Readiness and List everywhere

    static let listMarketplaces = MarketplaceActions.order

    func choice(_ marketplace: String) -> ListChoice? {
        choices.first { $0.marketplace == marketplace }
    }

    /// Reads the saved listing's field check and marketplace states. A failed read
    /// leaves the tabs without a readiness mark rather than a wrong one.
    func loadReadiness() async {
        let shown = marketplaceTabs.filter(Self.listMarketplaces.contains)
        guard !shown.isEmpty else { return choices = [] }
        async let acting = try? api.runtime().actionMarketplaces
        async let check = try? api.marketplacePreflight(listingID)
        async let states = try? api.nativeMarketplaceStates(listingID)
        async let live = try? api.marketplaceLiveListings(listingID)
        let (canAct, preflight, drafts, listings) = await (Set(acting ?? []), check, states ?? [:], live ?? [:])
        let soldSomewhere = listings.values.contains { $0.soldHere == true }
        // A check for an older revision would describe fields since changed.
        let current = preflight?.revisionID == revisionID ? preflight : nil
        choices = shown.map { marketplace in
            ListChoice.make(marketplace, canAct: canAct.contains(marketplace), check: current?.marketplaces[marketplace],
                            draft: drafts[marketplace], live: listings[marketplace], soldSomewhere: soldSomewhere)
        }
    }

    /// Starts List on each marketplace the seller picked and confirmed. Returns what failed, if anything.
    func list(on marketplaces: [String], confirmation: SellerConfirmation) async -> String? {
        guard let revisionID else { return "Save the listing first." }
        var failures: [String] = []
        await withTaskGroup(of: String?.self) { group in
            for marketplace in marketplaces {
                group.addTask { [api, listingID] in
                    do {
                        try await api.listOnMarketplace(listingID, marketplace: marketplace, revisionID: revisionID,
                                                        confirmation: confirmation)
                        return nil
                    } catch {
                        return "\(Marketplaces.name(marketplace)): \(error.localizedDescription)"
                    }
                }
            }
            for await failure in group { if let failure { failures.append(failure) } }
        }
        await loadReadiness()
        return failures.isEmpty ? nil : failures.joined(separator: "\n")
    }

    /// Saves the listing, then the seller's notes. Returns true when both saved.
    func save() async -> Bool {
        var fields: GeneralFields
        let noteChanges: [String: JSONValue]
        do {
            fields = try validatedFields()
            // A General Size edit supersedes the original photo tag, even when notes save too.
            if fields.size != saved.fields.size { form.sellerInputs.size = "" }
            noteChanges = try form.sellerInputs.noteChanges(since: saved.sellerInputs)
        } catch {
            saveError = error.localizedDescription
            return false
        }
        fields.title = fields.title.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !fields.title.isEmpty else {
            saveError = "Enter a title."
            return false
        }
        isSaving = true
        defer { isSaving = false }
        if fields != saved.fields || !pending.isEmpty {
            var listing = fields.applied(to: document, changedFrom: saved.fields)
            for (path, value) in pending { listing.set(value, at: path) }
            do {
                let result = try await api.saveListing(listingID, ListingSave(
                    listing: listing, expectedRevisionID: revisionID ?? ""))
                pending = [:]
                document = result.listing
                revisionID = result.revisionID
                scheduledPublishAt = nil
                // The server recomputes marketplace rows (earnings, category
                // fields); the tabs keep showing theirs until the new ones arrive.
                prefetchForms(refresh: true)
                let reloaded = Self.form(from: document)
                form.fields = reloaded.fields
                form.price = reloaded.price
                form.cost = reloaded.cost
                form.quantity = reloaded.quantity
                form.weightLb = reloaded.weightLb
                form.weightOz = reloaded.weightOz
                form.labels = reloaded.labels
                saved.fields = reloaded.fields
                saved.price = reloaded.price
                saved.cost = reloaded.cost
                saved.quantity = reloaded.quantity
                saved.weightLb = reloaded.weightLb
                saved.weightOz = reloaded.weightOz
                saved.labels = reloaded.labels
            } catch let error as APIError where error.isConflict {
                hasConflict = true
                return false
            } catch {
                saveError = error.localizedDescription
                return false
            }
        }
        Task { await loadReadiness() }
        if form.sellerInputs != saved.sellerInputs {
            do {
                try await api.saveNotes(listingID, changes: noteChanges)
                saved.sellerInputs = form.sellerInputs
            } catch {
                saveError = "Your listing saved, but your notes didn't: \(error.localizedDescription)"
                return false
            }
        }
        forgetStash()
        return true
    }

    // MARK: Marketplace tabs

    private struct FormLoad {
        let revisionID: String?
        let task: Task<Bool, Never>
    }

    /// Loads a tab's form, or joins the download already running for it.
    /// The download belongs to the model: leaving the tab doesn't stop it.
    func loadForm(_ marketplace: String) async {
        _ = await loadFormResult(marketplace)
    }

    private func loadFormResult(_ marketplace: String) async -> Bool {
        await startFormLoad(marketplace).value
    }

    func isReloadingFields(_ marketplace: String) -> Bool { reloadingForms.contains(marketplace) }

    /// Reload fields is allowed only on the saved revision with no edits waiting to save.
    func canReloadFields(_ marketplace: String) -> Bool {
        hasLoaded && !isLoading && !isSaving && !hasChanges && revisionID != nil
            && reloadingForms.isEmpty
    }

    /// Rebuilds this marketplace's saved fields on the server and reloads the
    /// listing, its form and readiness so List uses the new revision.
    @discardableResult
    func reloadFields(_ marketplace: String) async -> Bool {
        guard canReloadFields(marketplace), revisionID != nil else { return false }
        reloadingForms.insert(marketplace)
        formReloadErrors[marketplace] = nil
        defer { reloadingForms.remove(marketplace) }
        let name = Marketplaces.name(marketplace)
        for attempt in 0..<2 {
            guard let startingRevision = revisionID else { return false }
            var savedRevision: String?
            do {
                let result = try await api.refreshMarketplaceForm(listingID, marketplace: marketplace, revisionID: startingRevision)
                savedRevision = result.revisionID
                // A save sends the whole document: read the saved revision so it carries
                // the refreshed marketplace contract instead of replacing it.
                let doc = try await api.listing(listingID)
                if !hasChanges {
                    let reloaded = Self.form(from: doc.listing)
                    form.fields = reloaded.fields
                    form.price = reloaded.price
                    form.cost = reloaded.cost
                    form.quantity = reloaded.quantity
                    form.weightLb = reloaded.weightLb
                    form.weightOz = reloaded.weightOz
                    form.labels = reloaded.labels
                    saved.fields = reloaded.fields
                    saved.price = reloaded.price
                    saved.cost = reloaded.cost
                    saved.quantity = reloaded.quantity
                    saved.weightLb = reloaded.weightLb
                    saved.weightOz = reloaded.weightOz
                    saved.labels = reloaded.labels
                }
                document = doc.listing
                revisionID = doc.currentRevisionID ?? result.revisionID
                let formLoaded = await loadFormResult(marketplace)
                if !formLoaded {
                    formReloadErrors[marketplace] = "Fields were saved, but the refreshed \(name) form could not be loaded. Press Reload fields to try again."
                }
                await loadReadiness()
                return formLoaded
            } catch let error as APIError where error.isConflict && attempt == 0 {
                // Another device or tab saved first; reload its revision and retry once.
                await load()
                continue
            } catch {
                if let savedRevision {
                    if revisionID == startingRevision { revisionID = savedRevision }
                    formReloadErrors[marketplace] = "Fields were saved, but the refreshed \(name) form could not be loaded. Press Reload fields to try again."
                } else {
                    formReloadErrors[marketplace] = MarketplaceActions.reloadFailureMessage(
                        marketplace: marketplace, detail: error.localizedDescription)
                }
                return false
            }
        }
        return false
    }

    /// Starts every tab's form at once, so switching tabs finds it ready.
    /// `refresh` asks again for forms already loaded, keeping them on screen meanwhile.
    func prefetchForms(refresh: Bool = false) {
        for marketplace in marketplaceTabs where refresh || forms[marketplace] == nil {
            startFormLoad(marketplace)
        }
    }

    @discardableResult
    private func startFormLoad(_ marketplace: String) -> Task<Bool, Never> {
        if let running = formLoads[marketplace] {
            if running.revisionID == revisionID { return running.task }
            // Asked for a revision since replaced.
            running.task.cancel()
        }
        let revision = revisionID
        formErrors[marketplace] = nil
        let task = Task {
            let result: Result<NativeForm, Error>
            do {
                result = .success(try await api.nativeForm(listingID, marketplace: marketplace))
            } catch {
                result = .failure(error)
            }
            self.finishFormLoad(marketplace, revision: revision, result)
            if case .success = result { return true }
            return false
        }
        formLoads[marketplace] = FormLoad(revisionID: revision, task: task)
        return task
    }

    private func finishFormLoad(_ marketplace: String, revision: String?, _ result: Result<NativeForm, Error>) {
        // A download for a replaced revision says nothing about the current one.
        guard revision == revisionID else { return }
        formLoads[marketplace] = nil
        switch result {
        case .success(let form):
            forms[marketplace] = form
            formErrors[marketplace] = nil
        case .failure(let error) where error.isCancellation:
            // Not loaded, not failed: the tab asks again when it shows.
            break
        case .failure(let error):
            // A form already on screen stays; only a tab with nothing to show reports the error.
            if forms[marketplace] == nil { formErrors[marketplace] = error.localizedDescription }
        }
    }

    /// Per-marketplace price paths (`MARKETPLACE_PRICE_KEYS` in `listing-editor-fields.json`).
    nonisolated static let marketplacePriceKeys: [String: String] = [
        "ebay": "ebay_specifics.price",
        "poshmark": "poshmark_specifics.poshmarkPrice",
        "mercari": "mercari_specifics.price",
        "depop": "depop_specifics.price",
        "etsy": "etsy_specifics.price",
    ]

    nonisolated static func storagePath(for field: NativeField, marketplace: String?) -> String {
        if field.path == "price", let marketplace, let key = marketplacePriceKeys[marketplace] {
            return key
        }
        return field.path
    }

    private func isSellerLocked(_ path: String) -> Bool {
        guard case .array(let fields)? = document["seller_fields"] else { return false }
        return fields.contains { $0.text == path }
    }

    /// What a marketplace control shows: an unsaved edit, else the saved
    /// listing value when it fits the field, else the form's own value.
    func value(_ field: NativeField, marketplace: String? = nil) -> JSONValue? {
        if field.locked { return field.value }
        if field.path == "mercari_specifics.brand", current(at: "mercari_specifics.noBrand") == .bool(true) {
            return .string("")
        }
        let path = Self.storagePath(for: field, marketplace: marketplace)
        if let edit = pending[path] { return edit }
        let isMarketplacePrice = marketplace.flatMap { Self.marketplacePriceKeys[$0] } == path
        if isMarketplacePrice, !isSellerLocked(path) {
            if let generalPrice = document.value(at: "price"), generalPrice != .null, generalPrice != .string(""), fits(field, generalPrice) {
                return generalPrice
            }
            return field.value
        }
        if let saved = document.value(at: path), saved != .null, saved != .string(""), fits(field, saved) {
            return saved
        }
        return field.value
    }

    func setValue(_ value: JSONValue, for field: NativeField, marketplace: String? = nil) {
        guard !field.locked else { return }
        let path = Self.storagePath(for: field, marketplace: marketplace)
        pending[path] = value
        // A new category or similar choice empties the fields that depend on it.
        let booleanPaths = Set(forms.values.flatMap(\.fields).filter { $0.inputType == "boolean" }.map(\.path))
        for dependent in field.clears {
            pending[dependent] = dependent.hasSuffix(".attributes") ? .object([:])
                : dependent.hasSuffix(".inventoryRows") ? .array([])
                : (booleanPaths.contains(dependent) || dependent == "mercari_specifics.noBrand") ? .bool(false)
                : .string("")
        }
    }

    /// An unsaved edit at a listing path, else the saved value.
    func current(at path: String) -> JSONValue? {
        pending[path] ?? document.value(at: path)
    }

    func setValue(_ value: JSONValue, at path: String) {
        pending[path] = value
    }

    /// A category picked but not saved yet: its own rows load after Save.
    func categoryChanged(_ marketplace: String) -> Bool {
        pending["direct_category_ids.\(marketplace)"] != nil
    }

    private func fits(_ field: NativeField, _ value: JSONValue) -> Bool {
        guard field.selectionOnly, !field.options.isEmpty else { return true }
        let known = field.choices.known
        switch value {
        case .array(let items): return items.allSatisfy { known.contains($0.text) }
        default: return known.contains(value.text)
        }
    }

    private static func form(from listing: [String: JSONValue]) -> Form {
        let fields = GeneralFields(listing: listing)
        var form = Form()
        form.fields = fields
        form.price = GeneralFields.text(fields.price)
        form.cost = GeneralFields.text(fields.cost)
        form.quantity = fields.quantity.map { String($0) } ?? ""
        form.weightLb = GeneralFields.text(fields.weightLb)
        form.weightOz = GeneralFields.text(fields.weightOz)
        form.labels = fields.labels.joined(separator: ", ")
        return form
    }

    private func validatedFields() throws -> GeneralFields {
        var fields = form.fields
        fields.price = try Self.number(form.price, name: "Price")
        fields.cost = try Self.number(form.cost, name: "Cost")
        fields.weightLb = try Self.number(form.weightLb, name: "Weight (lb)")
        fields.weightOz = try Self.number(form.weightOz, name: "Weight (oz)")
        let quantity = form.quantity.trimmingCharacters(in: .whitespaces)
        if quantity.isEmpty {
            fields.quantity = nil
        } else if let value = Int(quantity), value >= 1 {
            fields.quantity = value
        } else {
            throw InputError("Quantity must be a whole number of 1 or more.")
        }
        fields.labels = form.labels
            .split(separator: ",")
            .map { $0.trimmingCharacters(in: .whitespaces) }
            .filter { !$0.isEmpty }
        // Unchanged text keeps the loaded value exactly, so "12.50" typed back
        // as "12.5" does not count as an edit.
        if form.price == saved.price { fields.price = saved.fields.price }
        if form.cost == saved.cost { fields.cost = saved.fields.cost }
        if form.weightLb == saved.weightLb { fields.weightLb = saved.fields.weightLb }
        if form.weightOz == saved.weightOz { fields.weightOz = saved.fields.weightOz }
        if form.labels == saved.labels { fields.labels = saved.fields.labels }
        return fields
    }

    private static func number(_ text: String, name: String) throws -> Double? {
        var trimmed = text.trimmingCharacters(in: .whitespaces)
            .replacingOccurrences(of: "$", with: "")
        // A keypad that types "12,50" means 12.50; "1,200.00" uses grouping.
        trimmed = trimmed.contains(".")
            ? trimmed.replacingOccurrences(of: ",", with: "")
            : trimmed.replacingOccurrences(of: ",", with: ".")
        if trimmed.isEmpty { return nil }
        guard let value = Double(trimmed), value >= 0, value.isFinite else {
            throw InputError("\(name) must be a number.")
        }
        return value
    }
}

struct InputError: LocalizedError {
    let message: String
    init(_ message: String) { self.message = message }
    var errorDescription: String? { message }
}
