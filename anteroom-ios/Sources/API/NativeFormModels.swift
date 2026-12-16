import Foundation

/// A direct marketplace tab, built by the server from that marketplace's own
/// listing form (`/api/conversations/{id}/native-marketplaces/{m}/form`):
/// the same fields, labels, sections and order, no more and no fewer.
struct NativeForm: Decodable, Sendable {
    let marketplace: String
    let categoryID: String?
    var fields: [NativeField]
    /// True when a retry can restore choices missing from this otherwise usable form.
    var reloadRecommended: Bool? = nil

    enum CodingKeys: String, CodingKey {
        case marketplace, fields
        case categoryID = "category_id"
        case reloadRecommended = "reload_recommended"
    }

    var recommendsReload: Bool { reloadRecommended == true }
}

struct NativeField: Decodable, Identifiable, Sendable {
    var key: String
    var path: String
    var label: String
    var value: JSONValue?
    var required: Bool
    var multi: Bool
    var selectionOnly: Bool
    /// The labels offered, in order; change them with `setChoices` so `choices` follows.
    private(set) var options: [String]
    /// Label → stored value.
    private(set) var optionValues: [String: String]
    /// The same choices looked up by stored value, built once per list.
    private(set) var choices = ChoiceIndex(options: [], optionValues: [:])
    var inputType: String
    var presentation: String?
    var help: String?
    var choicesLoading: Bool
    var suggestedAdRate: String?
    var section: String?
    var half: Bool
    /// A quarter-width field, such as eBay's package weight in pounds beside ounces.
    var quarter: Bool
    var locked: Bool
    var maxLength: Int?
    var maxValues: Int?
    var placeholder: String?
    var clears: [String]
    var categorySpecific: Bool
    var inventoryGroups: [InventoryGroup]
    var optionAmounts: [String: Double]
    var inventorySystem: String?
    /// The link that shows this field ("See title options", "Show more"); hidden until then.
    var reveal: String?
    var minValue: Double?
    var step: Double?
    /// eBay: the aspects variations can differ by in this category.
    var variationAspects: [VariationAspect]
    /// A list the same for every listing (Mercari's brands): the form names it and the app downloads it once.
    var choiceList: ChoiceListRef?

    var id: String { key }

    enum CodingKeys: String, CodingKey {
        case key, path, label, value, required, multi, options, help, section, locked, placeholder, clears, width, reveal, step, presentation
        case minValue = "min_value"
        case choicesLoading = "choices_loading"
        case suggestedAdRate = "suggested_ad_rate"
        case variationAspects = "variation_aspects"
        case choiceList = "choice_list"
        case selectionOnly = "selection_only"
        case optionValues = "option_values"
        case inputType = "input_type"
        case controlWidth = "control_width"
        case maxLength = "max_length"
        case maxValues = "max_values"
        case categorySpecific = "category_specific"
        case inventoryGroups = "inventory_groups"
        case optionAmounts = "option_amounts"
        case inventorySystem = "inventory_system"
    }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        key = try c.decode(String.self, forKey: .key)
        path = try c.decodeIfPresent(String.self, forKey: .path) ?? key
        label = try c.decodeIfPresent(String.self, forKey: .label) ?? ""
        value = try c.decodeIfPresent(JSONValue.self, forKey: .value)
        required = try c.decodeIfPresent(Bool.self, forKey: .required) ?? false
        multi = try c.decodeIfPresent(Bool.self, forKey: .multi) ?? false
        selectionOnly = try c.decodeIfPresent(Bool.self, forKey: .selectionOnly) ?? false
        options = try c.decodeIfPresent([String].self, forKey: .options) ?? []
        optionValues = try c.decodeIfPresent([String: String].self, forKey: .optionValues) ?? [:]
        inputType = try c.decodeIfPresent(String.self, forKey: .inputType) ?? "text"
        presentation = try c.decodeIfPresent(String.self, forKey: .presentation)
        help = try c.decodeIfPresent(String.self, forKey: .help)
        choicesLoading = try c.decodeIfPresent(Bool.self, forKey: .choicesLoading) ?? false
        suggestedAdRate = try c.decodeIfPresent(String.self, forKey: .suggestedAdRate)
        section = try c.decodeIfPresent(String.self, forKey: .section)
        let width = try c.decodeIfPresent(String.self, forKey: .controlWidth) ?? c.decodeIfPresent(String.self, forKey: .width)
        half = width == "half"
        quarter = width == "quarter"
        locked = try c.decodeIfPresent(Bool.self, forKey: .locked) ?? false
        maxLength = try c.decodeIfPresent(Int.self, forKey: .maxLength)
        maxValues = try c.decodeIfPresent(Int.self, forKey: .maxValues)
        placeholder = try c.decodeIfPresent(String.self, forKey: .placeholder)
        clears = try c.decodeIfPresent([String].self, forKey: .clears) ?? []
        categorySpecific = try c.decodeIfPresent(Bool.self, forKey: .categorySpecific) ?? false
        inventoryGroups = (try? c.decodeIfPresent([InventoryGroup].self, forKey: .inventoryGroups)) ?? []
        optionAmounts = (try? c.decodeIfPresent([String: Double].self, forKey: .optionAmounts)) ?? [:]
        inventorySystem = try c.decodeIfPresent(String.self, forKey: .inventorySystem)
        reveal = try c.decodeIfPresent(String.self, forKey: .reveal)
        minValue = try? c.decodeIfPresent(Double.self, forKey: .minValue)
        step = try? c.decodeIfPresent(Double.self, forKey: .step)
        variationAspects = (try? c.decodeIfPresent([VariationAspect].self, forKey: .variationAspects)) ?? []
        choiceList = try c.decodeIfPresent(ChoiceListRef.self, forKey: .choiceList)
        choices = ChoiceIndex(options: options, optionValues: optionValues)
    }

    mutating func setChoices(_ options: [String], _ optionValues: [String: String]) {
        self.options = options
        self.optionValues = optionValues
        choices = ChoiceIndex(options: options, optionValues: optionValues)
    }

    /// The label a stored value is shown as.
    func label(for stored: String) -> String {
        choices.labels[stored] ?? stored
    }

    /// The value a chosen label is stored as.
    func stored(for label: String) -> String {
        optionValues[label] ?? label
    }
}

/// A field's choices by stored value. Depop's brand list is about 21,700
/// entries, so the screen looks values up here instead of searching the list
/// each time it draws.
struct ChoiceIndex: Sendable {
    /// Every label and stored value the field accepts.
    let known: Set<String>
    /// Stored value → the label shown; the first label in the list's order wins.
    let labels: [String: String]

    init(options: [String], optionValues: [String: String]) {
        var labels: [String: String] = [:]
        labels.reserveCapacity(optionValues.count)
        for label in options {
            if let stored = optionValues[label], labels[stored] == nil { labels[stored] = label }
        }
        for (label, stored) in optionValues where labels[stored] == nil { labels[stored] = label }
        self.labels = labels
        known = Set(options).union(optionValues.values)
    }
}

/// A shared marketplace list a form names (`/api/catalog/choice-lists/{name}?v={version}`).
struct ChoiceListRef: Decodable, Hashable, Sendable {
    let name: String
    let version: String
}

/// The choices a shared list fills into the rows that name it.
struct ChoiceList: Decodable, Sendable {
    let options: [String]
    let optionValues: [String: String]

    enum CodingKeys: String, CodingKey {
        case options
        case optionValues = "option_values"
    }

    init(options: [String], optionValues: [String: String]) {
        self.options = options
        self.optionValues = optionValues
    }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        options = try c.decodeIfPresent([String].self, forKey: .options) ?? []
        optionValues = try c.decodeIfPresent([String: String].self, forKey: .optionValues) ?? [:]
    }
}

extension NativeForm {
    /// The form with each named shared list filled into its rows.
    func filled(with lists: [ChoiceListRef: ChoiceList]) -> NativeForm {
        var form = self
        for index in form.fields.indices {
            guard let ref = form.fields[index].choiceList, let list = lists[ref] else { continue }
            form.fields[index].setChoices(list.options, list.optionValues)
            form.fields[index].choiceList = nil
        }
        return form
    }
}

/// Poshmark's size sets: sizes per set, and the same sizes per sizing system.
struct InventoryGroup: Decodable, Sendable {
    struct Size: Decodable, Sendable {
        let id: String
        let label: String
        let equivalents: [String: String]?
    }

    let id: String
    let label: String
    let sizes: [Size]
    let systems: [String: [Size]]?

    func sizes(in system: String) -> [Size] { systems?[system] ?? sizes }
}

/// One Poshmark inventory row.
struct InventoryRow: Equatable, Sendable {
    var sizeSetID = ""
    var sizeID = ""
    var quantity = 1
    var sku = ""

    init(sizeSetID: String = "", sizeID: String = "", quantity: Int = 1, sku: String = "") {
        self.sizeSetID = sizeSetID
        self.sizeID = sizeID
        self.quantity = quantity
        self.sku = sku
    }

    init?(_ value: JSONValue) {
        guard case .object(let row) = value else { return nil }
        sizeSetID = row["sizeSetId"]?.text ?? ""
        sizeID = row["sizeId"]?.text ?? ""
        quantity = row["quantity"]?.number.map { Int($0) } ?? 1
        sku = row["sku"]?.text ?? ""
    }

    var json: JSONValue {
        .object(["sizeSetId": .string(sizeSetID), "sizeId": .string(sizeID), "quantity": .int(quantity), "sku": .string(sku)])
    }
}

extension Dictionary where Key == String, Value == JSONValue {
    /// The value at a dotted listing path ("poshmark_specifics.smartSell.enabled").
    func value(at path: String) -> JSONValue? {
        var current: JSONValue = .object(self)
        for part in path.split(separator: ".").map(String.init) {
            guard case .object(let object) = current, let next = object[part] else { return nil }
            current = next
        }
        return current
    }

    /// Writes a value at a dotted path, creating objects on the way and
    /// leaving every sibling value untouched.
    mutating func set(_ value: JSONValue, at path: String) {
        let parts = path.split(separator: ".").map(String.init)
        guard let first = parts.first else { return }
        if parts.count == 1 {
            self[first] = value
            return
        }
        var child: [String: JSONValue]
        if case .object(let existing)? = self[first] { child = existing } else { child = [:] }
        child.set(value, at: parts.dropFirst().joined(separator: "."))
        self[first] = .object(child)
    }
}

/// Poshmark's seller fee, read 2026-10-27: $2.95 under $15, 20% from $15,
/// then the seller's shipping discount, floored at $0 (nativeFormStability.ts).
func poshmarkEarnings(price: Double?, discount: Double = 0) -> String {
    guard let price, price > 0 else { return "" }
    let cents = (price * 100).rounded()
    let fee = price < 15 ? 295 : (price * 20).rounded()
    let off = (discount * 100).rounded()
    return String(format: "$%.2f", max(0, cents - fee - off) / 100)
}
