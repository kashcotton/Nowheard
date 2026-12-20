import XCTest
@testable import AirScrobble

final class Stub: URLProtocol {
    static var respond: (URLRequest) -> (Int, JSON) = { _ in (500, [:]) }
    override class func canInit(with request: URLRequest) -> Bool { true }
    override class func canonicalRequest(for request: URLRequest) -> URLRequest { request }
    override func startLoading() {
        let (code, body) = Self.respond(request)
        let response = HTTPURLResponse(url: request.url!, statusCode: code, httpVersion: nil, headerFields: nil)!
        client?.urlProtocol(self, didReceive: response, cacheStoragePolicy: .notAllowed)
        client?.urlProtocol(self, didLoad: try! JSONSerialization.data(withJSONObject: body))
        client?.urlProtocolDidFinishLoading(self)
    }
    override func stopLoading() {}
}

final class MusicTests: XCTestCase {
    let id = "1234567890123456789012"
    let a = Song(title: "A", artist: "First")
    let b = Song(title: "B", artist: "Second")
    let c = Song(title: "C", artist: "Third")

    func testPlaylistLinks() {
        XCTAssertEqual(playlistID("https://open.spotify.com/playlist/" + id + "?si=abc"), id)
        XCTAssertEqual(playlistID("spotify:playlist:" + id), id)
        XCTAssertNil(playlistID("https://example.com/playlist/" + id))
        XCTAssertNil(playlistID("https://open.spotify.com/track/" + id))
    }

    func testCallback() throws {
        let login = Login(client: "example")
        XCTAssertThrowsError(try login.code(URL(string: Login.redirect + "?state=bad&code=abc")!))
        XCTAssertEqual(try login.code(URL(string: Login.redirect + "?state=\(login.state)&code=abc")!), "abc")
        XCTAssertFalse(login.url.absoluteString.contains(login.verifier))
        XCTAssertEqual(formEncode(["q": "a+b & c"]), "q=a%2Bb%20%26%20c")
    }

    func testInterleave() {
        XCTAssertEqual(weave([[a,c], [b,a]]), [a,b,c])
        XCTAssertEqual(weave([]), [])
    }

    func testMatching() {
        XCTAssertFalse(a.matches(["name": "A", "artists": [["name":"Second"]]]))
        XCTAssertTrue(a.matches(["name": "a", "artists": [["name":"first"]]]))
    }

    @MainActor
    func testFetch() async throws {
        let config = URLSessionConfiguration.ephemeral
        config.protocolClasses = [Stub.self]
        let service = Service(client: "test", refresh: "fixture", session: URLSession(configuration: config))
        var searches = 0
        var tokens = 0
        Stub.respond = { request in
            let url = request.url!
            let song: JSON = ["name":"A", "artists":[["name":"First"]], "uri":"spotify:track:1"]
            switch url.lastPathComponent {
            case "token":
                tokens += 1
                return (200, ["access_token":"token"])
            case "search":
                searches += 1
                return (200, ["tracks":["items":[song]]])
            case "items":
                if url.query!.contains("offset=0") {
                    return (200, ["items":[["item":song]], "next":"https://example.com"])
                }
                return (200, ["items":[["track":song]]])
            default: return (200, ["name":"Test"])
            }
        }
        let list = try await service.loadPlaylist(id)
        XCTAssertEqual(list.songs, [a,a])
        for _ in 0..<2 {
            let uri = try await service.match(a)
            XCTAssertEqual(uri, "spotify:track:1")
        }
        XCTAssertEqual(searches, 1)
        XCTAssertEqual(tokens, 1)
        Stub.respond = { _ in (403, [:]) }
        do { _ = try await service.loadPlaylist(id); XCTFail() }
        catch { XCTAssertTrue(error.localizedDescription.contains("denied")) }
    }
}

extension MusicTests {
    @MainActor
    func testPrivateMixWrites() async throws {
        let config = URLSessionConfiguration.ephemeral
        config.protocolClasses = [Stub.self]
        let service = Service(client: "test", refresh: "fixture", session: URLSession(configuration: config))
        var requests = [String]()
        let uri = "spotify:track:abc"
        let playlist = id
        var saved: String?
        Stub.respond = { request in
            if request.url!.lastPathComponent == "token" { return (200, ["access_token":"token"]) }
            requests.append(request.httpMethod! + " " + request.url!.path)
            if request.httpMethod == "POST" { return (201, ["id":playlist]) }
            if request.httpMethod == "PUT" {
                XCTAssertEqual(saved, playlist)
                return (200, ["snapshot_id":"one"])
            }
            return (200, ["items":[["item":["uri":uri]]]])
        }
        let wrote = try await service.publish([uri], to: nil) { saved = $0 }
        XCTAssertTrue(wrote)
        let again = try await service.publish([uri], to: saved) { _ in XCTFail() }
        XCTAssertFalse(again)
        XCTAssertEqual(requests, ["POST /v1/me/playlists", "PUT /v1/playlists/\(id)/items", "GET /v1/playlists/\(id)/items"])
        do { _ = try await service.publish([], to: saved) { _ in XCTFail() }; XCTFail() }
        catch { XCTAssertEqual(requests.count, 3) }
        Stub.respond = { request in
            XCTAssertEqual(request.httpMethod, "GET")
            return (500, [:])
        }
        do { _ = try await service.publish([uri], to: saved) { _ in XCTFail() }; XCTFail() }
        catch { XCTAssertTrue(error.localizedDescription.contains("500")) }
    }
}
