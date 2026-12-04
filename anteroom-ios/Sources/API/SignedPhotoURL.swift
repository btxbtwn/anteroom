import Foundation

/// Content-Type negotiated by hosted photo routes when returning a reused
/// Supabase Smart CDN signed URL instead of proxying photo bytes through Fly.
enum SignedPhotoURL {
    static let mediaType = "application/vnd.anteroom.signed-url+json"
    static let acceptHeader = "\(mediaType), image/jpeg, image/*;q=0.8"
    static let directAcceptHeader = "image/jpeg, image/*;q=0.8"

    private struct Payload: Decodable {
        let url: String
    }

    static func isSignedURLResponse(_ response: HTTPURLResponse) -> Bool {
        guard let contentType = response.value(forHTTPHeaderField: "Content-Type") else { return false }
        let mime = contentType.split(separator: ";", maxSplits: 1).first?
            .trimmingCharacters(in: .whitespacesAndNewlines)
            .lowercased()
        return mime == mediaType
    }

    /// Parses and validates a signed Storage URL payload, returning nil for
    /// anything outside the private photo bucket's signed URL path.
    static func parse(_ data: Data, apiBaseURL: URL? = nil) -> URL? {
        guard let payload = try? JSONDecoder().decode(Payload.self, from: data),
              let url = URL(string: payload.url),
              isTrusted(url, apiBaseURL: apiBaseURL)
        else { return nil }
        return url
    }

    static func isTrusted(_ url: URL, apiBaseURL: URL? = nil) -> Bool {
        guard let scheme = url.scheme?.lowercased(),
              let host = url.host?.lowercased()
        else { return false }
        let loopback = host == "127.0.0.1" || host == "localhost" || host == "::1"
        guard scheme == "https" || (scheme == "http" && loopback) else { return false }
        guard url.path.contains("/storage/v1/object/sign/anteroom-photos/") else { return false }
        if let apiBaseURL,
           apiBaseURL.scheme?.lowercased() == scheme,
           apiBaseURL.host?.lowercased() == host,
           apiBaseURL.port == url.port,
           url.path.hasPrefix("/api/") {
            return false
        }
        let components = URLComponents(url: url, resolvingAgainstBaseURL: false)
        let token = components?.queryItems?.first(where: { $0.name == "token" })?.value ?? ""
        return !token.isEmpty
    }
}
