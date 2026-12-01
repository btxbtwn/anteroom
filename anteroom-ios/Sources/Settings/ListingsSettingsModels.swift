import Foundation

struct MarketplaceSettings: Decodable, Sendable {
    struct Item: Decodable, Identifiable, Sendable {
        let id: String
        let label: String
        let fillable: Bool
    }
    let available: [Item]
    let selected: [String]
}

struct PackageDimensions: Codable, Equatable, Sendable {
    var length: Int
    var width: Int
    var height: Int
}

struct HiddenField: Decodable, Identifiable, Sendable {
    let marketplace: String
    let field: String
    let label: String?
    var id: String { marketplace + "|" + field }
}

struct HiddenFields: Decodable, Sendable {
    let always: [HiddenField]
}

struct ListingFormulas: Decodable, Sendable {
    let title: String
    let description: String
    let titleEnabled: Bool
    let descriptionEnabled: Bool
    let defaultTitle: String
    let defaultDescription: String

    enum CodingKeys: String, CodingKey {
        case title, description
        case titleEnabled = "title_enabled"
        case descriptionEnabled = "description_enabled"
        case defaultTitle = "default_title"
        case defaultDescription = "default_description"
    }

    init(from decoder: Decoder) throws {
        let container = try decoder.container(keyedBy: CodingKeys.self)
        title = try container.decode(String.self, forKey: .title)
        description = try container.decode(String.self, forKey: .description)
        defaultTitle = try container.decode(String.self, forKey: .defaultTitle)
        defaultDescription = try container.decode(String.self, forKey: .defaultDescription)
        titleEnabled = try container.decodeIfPresent(Bool.self, forKey: .titleEnabled) ?? !title.isEmpty
        descriptionEnabled = try container.decodeIfPresent(Bool.self, forKey: .descriptionEnabled) ?? !description.isEmpty
    }
}
