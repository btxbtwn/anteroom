import Foundation

private func decodeFormulas(_ json: String) -> ListingFormulas {
    let data = Data(json.utf8)
    return try! JSONDecoder().decode(ListingFormulas.self, from: data)
}

@main
struct ListingFormulasTests {
    static func main() {
        let optedOut = decodeFormulas("""
        {
          "ok": true,
          "title": "",
          "description": "",
          "title_enabled": false,
          "description_enabled": false,
          "default_title": "{BRAND} {SIZE} {VIBE} {ITEM} {COLOR} {FIT}",
          "default_description": "{vibe}",
          "blocks": [
            {
              "id": "vibe",
              "label": "Vibe",
              "detail": "Style sentence.",
              "snippet": "{vibe}",
              "default": true,
              "enabled": true
            }
          ]
        }
        """)
        precondition(!optedOut.titleEnabled && !optedOut.descriptionEnabled, "explicit false opt-in flags should decode as disabled")
        precondition(optedOut.blocks?.first?.default == true, "escaped default keyword on DescriptionFormulaBlock should decode")

        let optedOutWithDraft = decodeFormulas("""
        {
          "title": "{ITEM} by {BRAND}",
          "description": "Custom",
          "title_enabled": false,
          "description_enabled": true,
          "default_title": "{BRAND} {SIZE}",
          "default_description": "{vibe}"
        }
        """)
        precondition(!optedOutWithDraft.titleEnabled, "explicit title_enabled=false should stay false even when saved title text exists")
        precondition(optedOutWithDraft.descriptionEnabled, "explicit description_enabled=true should decode as true")

        let minimal = decodeFormulas("""
        {
          "title": "",
          "description": "",
          "default_title": "{BRAND} {SIZE}",
          "default_description": "{vibe}"
        }
        """)
        precondition(!minimal.titleEnabled && !minimal.descriptionEnabled, "missing opt-in flags should default to false")

        let update = ListingFormulasUpdate(title: "{BRAND} {ITEM}", description: nil, blocks: nil, titleEnabled: true, descriptionEnabled: false)
        let encoded = try! JSONSerialization.jsonObject(with: JSONEncoder().encode(update)) as! [String: Any]
        precondition(encoded["title"] as? String == "{BRAND} {ITEM}", "encoded update should include title")
        precondition(encoded["title_enabled"] as? Bool == true, "encoded update should include title_enabled")
        precondition(encoded["description_enabled"] as? Bool == false, "encoded update should include description_enabled")
        precondition(encoded["description"] == nil, "encoded update should omit nil description")
    }
}
