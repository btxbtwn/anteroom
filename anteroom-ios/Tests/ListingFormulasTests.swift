import Foundation

private var failures = 0
private func check(_ condition: Bool, _ message: String) {
    if !condition {
        fputs("FAIL: \(message)\n", stderr)
        failures += 1
    }
}

private func decodeFormulas(_ json: String) -> ListingFormulas {
    let data = Data(json.utf8)
    return try! JSONDecoder().decode(ListingFormulas.self, from: data)
}

@main
struct ListingFormulasTests {
    static func main() {
        let optedOut = decodeFormulas("""
        {
          "title": "",
          "description": "",
          "title_enabled": false,
          "description_enabled": false,
          "default_title": "{BRAND} {SIZE} {VIBE} {ITEM} {COLOR} {FIT}",
          "default_description": "{vibe}"
        }
        """)
        check(!optedOut.titleEnabled && !optedOut.descriptionEnabled, "explicit false opt-in flags should decode as disabled")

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
        check(!optedOutWithDraft.titleEnabled, "explicit title_enabled=false should stay false even when saved title text exists")
        check(optedOutWithDraft.descriptionEnabled, "explicit description_enabled=true should decode as true")

        let legacy = decodeFormulas("""
        {
          "title": "{BRAND} {ITEM}",
          "description": "",
          "default_title": "{BRAND} {SIZE}",
          "default_description": "{vibe}"
        }
        """)
        check(legacy.titleEnabled, "legacy payload with custom title should opt in automatically")
        check(!legacy.descriptionEnabled, "legacy payload with empty description should stay opted out")

        if failures > 0 {
            exit(1)
        }
    }
}
