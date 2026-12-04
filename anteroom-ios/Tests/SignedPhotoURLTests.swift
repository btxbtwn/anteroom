import Foundation

/// Signed photo URL negotiation and trust checks shared by photoData and photoThumbnailData.
@main
struct SignedPhotoURLTests {
    static func main() {
        let apiBase = URL(string: "https://myanteroom.com")!

        // Content-Type detection matches the vendor media type (with or without charset).
        let signedResponse = HTTPURLResponse(
            url: apiBase, statusCode: 200, httpVersion: "HTTP/1.1",
            headerFields: ["Content-Type": "application/vnd.anteroom.signed-url+json; charset=utf-8"])!
        let plainJsonResponse = HTTPURLResponse(
            url: apiBase, statusCode: 200, httpVersion: "HTTP/1.1",
            headerFields: ["Content-Type": "application/json"])!
        let imageResponse = HTTPURLResponse(
            url: apiBase, statusCode: 200, httpVersion: "HTTP/1.1",
            headerFields: ["Content-Type": "image/jpeg"])!
        precondition(SignedPhotoURL.isSignedURLResponse(signedResponse))
        precondition(!SignedPhotoURL.isSignedURLResponse(plainJsonResponse))
        precondition(!SignedPhotoURL.isSignedURLResponse(imageResponse))

        // Valid HTTPS Supabase signed Storage URL parses.
        let validHTTPS = #"{"url":"https://proj.supabase.co/storage/v1/object/sign/anteroom-photos/u/c/aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa.jpg?token=abc","expires_in":3600}"#
        precondition(SignedPhotoURL.parse(Data(validHTTPS.utf8), apiBaseURL: apiBase) != nil)

        // Valid loopback HTTP sandbox signed URL parses.
        let validSandbox = #"{"url":"http://127.0.0.1:4320/local/storage/v1/object/sign/anteroom-photos/u/c/aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa.t96.jpg?token=abc","expires_in":3600}"#
        precondition(SignedPhotoURL.parse(Data(validSandbox.utf8), apiBaseURL: URL(string: "http://127.0.0.1:4320")!) != nil)

        // Untrusted URLs are rejected.
        let invalidCases = [
            #"{"url":"http://proj.supabase.co/storage/v1/object/sign/anteroom-photos/u/c/a.jpg?token=abc"}"#, // non-HTTPS remote
            #"{"url":"https://proj.supabase.co/storage/v1/object/sign/anteroom-photos/u/c/a.jpg"}"#, // missing token
            #"{"url":"https://proj.supabase.co/storage/v1/object/public/other/a.jpg?token=abc"}"#, // wrong bucket/path
            #"{"url":"https://myanteroom.com/api/storage/v1/object/sign/anteroom-photos/a.jpg?token=abc"}"#, // app API path
            #"not-json"#,
        ]
        for bad in invalidCases {
            precondition(SignedPhotoURL.parse(Data(bad.utf8), apiBaseURL: apiBase) == nil, "Must reject \(bad)")
        }

        print("Signed photo URL tests passed")
    }
}
