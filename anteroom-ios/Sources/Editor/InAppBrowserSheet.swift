import SafariServices
import SwiftUI

/// Presents an HTTP(S) marketplace link inside SFSafariViewController so iOS
/// Universal Links do not hand it off to a third-party app that drops the path
/// (such as Mercari landing on its home screen instead of the listing).
struct InAppBrowserURL: Identifiable {
    let url: URL
    var id: String { url.absoluteString }
}

struct SafariView: UIViewControllerRepresentable {
    let url: URL

    func makeUIViewController(context: Context) -> SFSafariViewController {
        SFSafariViewController(url: url)
    }

    func updateUIViewController(_ uiViewController: SFSafariViewController, context: Context) {}
}
