import Foundation

/// The phone's version of the web's bulk upload window: picked photos are
/// grouped into items before anything is created. Desktop groups by folder;
/// a phone library has none, so the seller selects each item's photos.
struct BulkListingPlan: Equatable {
    struct Item: Identifiable, Equatable {
        let id: UUID
        /// Photo ids in listing order; the first is the cover.
        var photos: [UUID]
        var sku = ""
        var sizeTag = ""
        var sizeSuggested = false
        var sizeNeedsReview = false
        var sizeNote: String?
        /// Tag evidence stays separate from transient request errors.
        var sizeWarning: String?
        private let pickingOrder: [UUID]
        var sizeReadPhotos: [UUID] {
            let present = Set(photos)
            return pickingOrder.filter(present.contains)
        }
        var garment: SellerInputs.Garment = .top
        /// Typed or read values, keyed like the garment's fields.
        var measurements: [String: String] = [:]
        /// Fields filled from the photos and not yet touched by the seller.
        var suggested: Set<String> = []
        /// What the last photo reading found, in plain words.
        var readNote: String?

        init(id: UUID, photos: [UUID], pickingOrder: [UUID]? = nil) {
            self.id = id
            self.photos = photos
            self.pickingOrder = pickingOrder ?? photos
        }

        /// Only the chosen garment's values, with blanks dropped.
        var typedMeasurements: [String: String] {
            var out: [String: String] = [:]
            for field in garment.fields {
                let value = (measurements[field.key] ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
                if !value.isEmpty { out[field.key] = value }
            }
            return out
        }
    }

    /// Picked photos not yet in an item, in picking order.
    private(set) var loose: [UUID] = []
    private(set) var items: [Item] = []
    private var pickingOrder: [UUID] = []
    /// Quarter turns clockwise per photo. Photos upload as picked and the
    /// server turns them afterwards, as on the web.
    private(set) var turns: [UUID: Int] = [:]

    /// One listing holds at most this many photos (PhotoStrip's limit).
    static let photosPerItem = 30

    mutating func add(_ photos: [UUID]) {
        let added = photos.filter { !contains($0) }
        loose += added
        pickingOrder += added
    }

    /// Makes one item from the selected loose photos, keeping picking order.
    @discardableResult
    mutating func makeItem(from selection: Set<UUID>) -> Item? {
        let photos = loose.filter(selection.contains)
        guard !photos.isEmpty, photos.count <= Self.photosPerItem else { return nil }
        loose.removeAll(where: selection.contains)
        let item = Item(id: UUID(), photos: photos, pickingOrder: pickingOrder.filter(selection.contains))
        items.append(item)
        return item
    }

    /// Every loose photo becomes its own item, for one-photo items.
    mutating func makeItemEach() {
        items += loose.map { Item(id: UUID(), photos: [$0]) }
        loose = []
    }

    /// Breaks an item up; its photos go back to the loose photos.
    mutating func ungroup(_ id: Item.ID) {
        guard let index = items.firstIndex(where: { $0.id == id }) else { return }
        loose += items.remove(at: index).photos
    }

    /// Drops a photo from the plan, and any item it leaves empty.
    mutating func remove(_ photo: UUID, readingSizes: Set<UUID> = []) {
        loose.removeAll { $0 == photo }
        for index in items.indices where items[index].photos.contains(photo) {
            items[index].photos.removeAll { $0 == photo }
            if items[index].sizeSuggested {
                items[index].sizeTag = ""
                items[index].sizeSuggested = false
                items[index].sizeWarning = nil
                items[index].sizeNeedsReview = true
                items[index].sizeNote = "A photo was removed, so the size read from it was cleared. Read size tags again or type the size."
            } else if items[index].sizeWarning != nil {
                items[index].sizeWarning = nil
                items[index].sizeNeedsReview = true
                items[index].sizeNote = "A photo was removed, so the earlier tag check no longer applies. Read size tags again or check the tag."
            } else if readingSizes.contains(items[index].id) {
                items[index].sizeNeedsReview = items[index].sizeNeedsReview
                    || items[index].sizeTag.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty
                items[index].sizeNote = "A photo was removed while reading. Read size tags again or type the size."
            }
        }
        items.removeAll { $0.photos.isEmpty }
        turns[photo] = nil
        pickingOrder.removeAll { $0 == photo }
    }

    /// Photos only move within their own item; the first one is the cover.
    mutating func movePhotos(in id: Item.ID, from source: IndexSet, to destination: Int) {
        update(id) { $0.photos.move(fromOffsets: source, toOffset: destination) }
    }

    mutating func makeCover(_ photo: UUID, in id: Item.ID) {
        update(id) { item in
            guard let index = item.photos.firstIndex(of: photo) else { return }
            item.photos.insert(item.photos.remove(at: index), at: 0)
        }
    }

    /// Turns a photo a quarter turn: 1 is clockwise, -1 is left.
    mutating func rotate(_ photo: UUID, by quarters: Int) {
        let next = (((turns[photo] ?? 0) + quarters) % 4 + 4) % 4
        turns[photo] = next == 0 ? nil : next
    }

    func quarterTurns(_ photo: UUID) -> Int { turns[photo] ?? 0 }

    /// The rotate route's degrees for a photo (clockwise; -90 is left), or nil when upright.
    func rotationDegrees(_ photo: UUID) -> Int? {
        switch quarterTurns(photo) {
        case 1: return 90
        case 2: return 180
        case 3: return -90
        default: return nil
        }
    }

    mutating func setSKU(_ sku: String, for id: Item.ID) {
        update(id) { $0.sku = sku }
    }

    mutating func setSizeTag(_ sizeTag: String, for id: Item.ID) {
        update(id) {
            $0.sizeTag = sizeTag
            $0.sizeSuggested = false
            $0.sizeNeedsReview = false
            $0.sizeNote = nil
            $0.sizeWarning = nil
        }
    }

    /// Photo identities determine size evidence; rearranging them does not invalidate a read.
    private func matchesSizeRead(_ captured: Item) -> Bool {
        guard let current = items.first(where: { $0.id == captured.id }) else { return false }
        return Set(current.photos) == Set(captured.photos)
    }

    /// Both network completion paths use the same evidence check and current manual input.
    mutating func completeSizeRead(_ result: Result<SizeTagReadResult, Error>, from captured: Item) {
        guard matchesSizeRead(captured) else { return }
        switch result {
        case .success(let reading): applySizeTag(reading, to: captured.id)
        case .failure(let error): failSizeTag(error.localizedDescription, for: captured.id)
        }
    }

    mutating func applySizeTag(_ result: SizeTagReadResult, to id: Item.ID) {
        update(id) { item in
            let typed = item.sizeSuggested ? "" : item.sizeTag.trimmingCharacters(in: .whitespacesAndNewlines)
            let size = result.size?.trimmingCharacters(in: .whitespacesAndNewlines) ?? ""
            // An inconclusive reread supplies no evidence to resolve an earlier warning.
            if !typed.isEmpty, item.sizeNeedsReview,
               result.status == "not_found" || result.status == "unreadable" {
                if let warning = item.sizeWarning { item.sizeNote = warning }
                return
            }
            item.sizeSuggested = false
            item.sizeNeedsReview = false
            item.sizeNote = nil
            item.sizeWarning = nil
            item.sizeTag = typed
            if result.status == "accepted", !size.isEmpty, result.photosRead > 0 {
                if typed.isEmpty {
                    item.sizeTag = size
                    item.sizeSuggested = true
                    item.sizeNote = "Size filled from the tag. Check it."
                } else if typed.caseInsensitiveCompare(size) == .orderedSame {
                    item.sizeNote = "Size matches the tag."
                } else {
                    item.sizeNeedsReview = true
                    item.sizeNote = "The tag reads \(size). Check the size you typed."
                    item.sizeWarning = item.sizeNote
                }
            } else if result.status == "conflict" {
                item.sizeNeedsReview = true
                let next = typed.isEmpty ? "Check the tag and type the size." : "Check the size you typed."
                item.sizeNote = "The photos show different sizes (\(result.sizes.joined(separator: ", "))). \(next)"
                if !typed.isEmpty { item.sizeWarning = item.sizeNote }
            } else if typed.isEmpty {
                item.sizeNeedsReview = true
                item.sizeNote = result.status == "not_found" || result.photosRead == 0
                    ? "No size tag found in the photos. Type the size from the tag."
                    : "The size tag could not be read. Type the size from the tag."
            }
        }
    }

    mutating func failSizeTag(_ message: String, for id: Item.ID) {
        update(id) { item in
            if item.sizeSuggested { item.sizeTag = ""; item.sizeSuggested = false }
            let blank = item.sizeTag.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty
            item.sizeNeedsReview = item.sizeNeedsReview || blank
            item.sizeNote = message + (blank ? " Type the size from the tag." : "")
            if !blank, let warning = item.sizeWarning { item.sizeNote = "\(message) \(warning)" }
        }
    }

    mutating func setGarment(_ garment: SellerInputs.Garment, for id: Item.ID) {
        update(id) { $0.garment = garment }
    }

    /// A value the seller typed; it is no longer a suggestion.
    mutating func setMeasurement(_ key: String, _ value: String, for id: Item.ID) {
        update(id) { item in
            item.measurements[key] = value
            item.suggested.remove(key)
        }
    }

    mutating func setReadNote(_ note: String?, for id: Item.ID) {
        update(id) { $0.readNote = note }
    }

    /// Folds a photo reading into what the seller typed, like the web's
    /// applyReading: a typed value always wins, only blank fields take an
    /// accepted reading, and fields the photos couldn't settle are named.
    /// Ignored when the garment changed while the photos were being read.
    mutating func apply(_ reading: MeasurementReading, garment: SellerInputs.Garment, to id: Item.ID) {
        update(id) { item in
            guard item.garment == garment else { return }
            guard reading.photosRead > 0 else {
                item.readNote = "No yardstick photo found."
                return
            }
            var filled: [String] = []
            var accepted = false
            var byHand: [String] = []
            var checks: [String] = []
            for field in garment.fields {
                let typed = (item.measurements[field.key] ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
                let read = reading.measurements[field.key]
                if read?.status == "accepted", let value = read?.value {
                    accepted = true
                    if typed.isEmpty {
                        item.measurements[field.key] = Self.inches(value)
                        filled.append(field.key)
                    }
                } else if typed.isEmpty {
                    if read?.status == "check_by_hand", let value = read?.value,
                       let reason = read?.reason, !reason.isEmpty {
                        checks.append("\(field.label) — read \(Self.inches(value)) in: \(reason)")
                    } else {
                        byHand.append(field.label)
                    }
                }
            }
            item.suggested.formUnion(filled)
            let firstLine: String
            if !filled.isEmpty {
                firstLine = "Filled from the photos. Check them."
            } else if !checks.isEmpty {
                firstLine = "Nothing was filled from the photos."
            } else if !accepted {
                firstLine = "The yardstick could not be read."
            } else {
                firstLine = "Nothing new could be read from the photos."
            }
            var parts = [firstLine]
            if !checks.isEmpty { parts.append("Check by hand: \(checks.joined(separator: "; ")).") }
            if !byHand.isEmpty { parts.append("Measure by hand: \(byHand.joined(separator: ", ")).") }
            item.readNote = parts.joined(separator: " ")
        }
    }

    private mutating func update(_ id: Item.ID, _ change: (inout Item) -> Void) {
        guard let index = items.firstIndex(where: { $0.id == id }) else { return }
        change(&items[index])
    }

    private func contains(_ photo: UUID) -> Bool {
        loose.contains(photo) || items.contains { $0.photos.contains(photo) }
    }

    /// 21.0 reads "21", 21.5 reads "21.5", as JavaScript's String(number) does.
    static func inches(_ value: Double) -> String {
        value == value.rounded() ? String(Int(value)) : String(value)
    }

    /// The same Item Details notes the web's bulk upload writes
    /// (bulkListingNotes): shared cost and labels, the item's SKU and size-tag note, and its
    /// garment and measurements when any were typed. Nil when there is nothing to write.
    static func notes(cog: String, labels: String, item: Item) throws -> String? {
        var inputs = SellerInputs()
        inputs.cog = cog.trimmingCharacters(in: .whitespacesAndNewlines)
        inputs.addLabel(labels)
        inputs.sku = item.sku.trimmingCharacters(in: .whitespacesAndNewlines)
        let sizeTag = item.sizeTag.trimmingCharacters(in: .whitespacesAndNewlines)
        if !sizeTag.isEmpty { inputs.size = sizeTag }
        let measured = item.typedMeasurements
        if !measured.isEmpty {
            inputs.garment = item.garment
            for (key, value) in measured { inputs.setMeasurement(key, value: value) }
        }
        let notes = try inputs.encodedNotes()
        return notes.isEmpty ? nil : notes
    }
}
