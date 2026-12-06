import Foundation

@main
struct SellerEmailTests {
    static func main() throws {
        let decoder = JSONDecoder()
        let response = Data(#"{"preferences":{},"recipient":"seller@example.test","sending_available":true}"#.utf8)
        let settings = try decoder.decode(SellerEmailSettings.self, from: response)
        precondition(!settings.preferences.enabled && settings.preferences.format == "html")
        precondition(settings.recipient == "seller@example.test" && settings.sendingAvailable)

        var selected = settings.preferences
        selected.enabled = true
        selected.kinds = ["still_listed": "instant", "item_sold": "daily"]
        selected.format = "plain"
        selected.includeSku = true
        selected.digestHour = 9
        selected.timezone = "America/Chicago"
        let input = SellerEmailPreviewInput(preferences: selected, example: "still_listed")
        let body = try JSONEncoder().encode(input)
        let request = try JSONSerialization.jsonObject(with: body) as? [String: Any]
        let preferences = request?["preferences"] as? [String: Any]
        precondition(preferences?["include_sku"] as? Bool == true)
        precondition(preferences?["digest_hour"] as? Int == 9)
        let reopened = try decoder.decode(SellerEmailPreviewInput.self, from: body)
        precondition(reopened == input)
        print("Seller email preference and preview contracts passed")
    }
}
