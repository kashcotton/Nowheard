import Foundation
import CryptoKit
import Security

struct Problem: LocalizedError {
    let message: String
    init(_ message: String) { self.message = message }
    var errorDescription: String? { message }
}

enum Vault {
    static func query(_ name: String) -> [String: Any] {
        [kSecClass as String: kSecClassGenericPassword,
         kSecAttrService as String: "com.kashcotton.AirScrobble",
         kSecAttrAccount as String: name]
    }

    static func read(_ name: String) -> String {
        var q = query(name)
        q[kSecReturnData as String] = true
        var result: CFTypeRef?
        guard SecItemCopyMatching(q as CFDictionary, &result) == errSecSuccess,
              let data = result as? Data else { return "" }
        return String(decoding: data, as: UTF8.self)
    }

    static func save(_ name: String, _ value: String) throws {
        let q = query(name)
        let fields = [kSecValueData as String: Data(value.utf8)]
        var status = SecItemUpdate(q as CFDictionary, fields as CFDictionary)
        if status == errSecItemNotFound {
            status = SecItemAdd(q.merging(fields) { _, new in new } as CFDictionary, nil)
        }
        guard status == errSecSuccess else { throw Problem("Keychain error (\(status)).") }
    }
}

typealias JSON = [String: Any]

func formEncode(_ fields: [String: String]) -> String {
    let allowed = CharacterSet.alphanumerics.union(CharacterSet(charactersIn: "-._~"))
    return fields.map { key, value in
        key + "=" + value.addingPercentEncoding(withAllowedCharacters: allowed)!
    }.joined(separator: "&")
}

struct Login {
    static let redirect = "airscrobble-spotify://callback"
    let client: String
    let state = UUID().uuidString
    let verifier = UUID().uuidString + UUID().uuidString
    let created = Date()

    var url: URL {
        let challenge = Data(SHA256.hash(data: Data(verifier.utf8))).base64EncodedString()
            .replacingOccurrences(of: "+", with: "-").replacingOccurrences(of: "/", with: "_")
            .replacingOccurrences(of: "=", with: "")
        let params = formEncode(["client_id": client, "response_type": "code", "redirect_uri": Self.redirect,
                             "state": state, "code_challenge": challenge, "code_challenge_method": "S256",
                             "scope": "playlist-read-private playlist-read-collaborative playlist-modify-private user-read-playback-state user-modify-playback-state"])
        return URL(string: "https://accounts.spotify.com/authorize?" + params)!
    }

    func code(_ url: URL) throws -> String {
        let items = URLComponents(url: url, resolvingAgainstBaseURL: false)?.queryItems
        guard url.scheme == "airscrobble-spotify", url.host == "callback",
              Date().timeIntervalSince(created) < 600,
              items?.first(where: { $0.name == "state" })?.value == state,
              let code = items?.first(where: { $0.name == "code" })?.value
        else { throw Problem("Spotify authorization failed or expired. Connect again.") }
        return code
    }
}

@MainActor
final class Service {
    let session: URLSession
    var matches = [Song: String]()
    let client: String
    var refresh: String
    private var token = ""
    private var expires = Date.distantPast
    private var retryAfter = Date.distantPast
    private var refreshing: Task<Void, Error>?

    init(client: String, refresh: String, session: URLSession = URLSession(configuration: .ephemeral)) {
        self.client = client
        self.refresh = refresh
        self.session = session
    }

    func invalidate() {
        refreshing?.cancel()
        session.invalidateAndCancel()
    }

    func authorize(_ fields: [String: String]) async throws {
        var request = URLRequest(url: URL(string: "https://accounts.spotify.com/api/token")!)
        request.httpMethod = "POST"
        request.setValue("application/x-www-form-urlencoded", forHTTPHeaderField: "Content-Type")
        request.httpBody = Data(formEncode(fields.merging(["client_id": client]) { _, v in v }).utf8)
        let (data, response) = try await session.data(for: request)
        guard (response as? HTTPURLResponse)?.statusCode == 200,
              let result = try JSONSerialization.jsonObject(with: data) as? JSON,
              let access = result["access_token"] as? String
        else { throw Problem("Spotify sign-in failed. Check the client ID and reconnect.") }
        try Task.checkCancellation()
        if let next = result["refresh_token"] as? String {
            try Vault.save("spotify-" + client, next)
            refresh = next
        }
        token = access
        expires = Date().addingTimeInterval((result["expires_in"] as? Double ?? 3600) - 90)
    }

    func api(_ path: String, _ method: String = "GET", _ body: JSON? = nil, retry: Bool = true) async throws -> JSON {
        guard Date() >= retryAfter else { throw Problem("Spotify rate limit. Retry after " + retryAfter.formatted()) }
        if Date() >= expires {
            if refreshing == nil {
                refreshing = Task {
                    defer { refreshing = nil }
                    try await authorize(["grant_type": "refresh_token", "refresh_token": refresh])
                }
            }
            try await refreshing?.value
        }
        try Task.checkCancellation()
        var request = URLRequest(url: URL(string: "https://api.spotify.com/v1/" + path)!, timeoutInterval: 15)
        request.httpMethod = method
        request.setValue("Bearer " + token, forHTTPHeaderField: "Authorization")
        if let body {
            request.httpBody = try JSONSerialization.data(withJSONObject: body)
            request.setValue("application/json", forHTTPHeaderField: "Content-Type")
        }
        let (data, response) = try await session.data(for: request)
        guard let http = response as? HTTPURLResponse else { throw Problem("Missing Spotify response.") }
        switch http.statusCode {
        case 204: return [:]
        case 200...299: return try JSONSerialization.jsonObject(with: data) as? JSON ?? [:]
        case 401 where retry:
            expires = .distantPast
            return try await api(path, method, body, retry: false)
        case 429:
            retryAfter = Date().addingTimeInterval(Double(http.value(forHTTPHeaderField: "Retry-After") ?? "") ?? 60)
            throw Problem("Spotify rate limit. Retry after " + retryAfter.formatted())
        case 403, 404:
            if path.hasPrefix("me/player") {
                throw Problem("Select an active Spotify Premium device and retry.")
            }
            guard path.hasPrefix("playlists/"), method == "GET" else {
                throw Problem("Spotify access denied. Check your Spotify account and permissions.")
            }
            throw Problem("Spotify denied access. Personalized Blends may only open in Spotify.")
        default: throw Problem("Spotify returned \(http.statusCode). Check access and permissions.")
        }
    }

    func lastFM(_ user: String, key: String, top: Bool = false) async throws -> [Song] {
        let params = formEncode(["user": user, "api_key": key, "format": "json", "period": "7day",
                             "method": top ? "user.getTopTracks" : "user.getRecentTracks",
                             "limit": top ? "20" : "1"])
        let url = URL(string: "https://ws.audioscrobbler.com/2.0/?" + params)!
        let (data, _) = try await session.data(for: URLRequest(url: url, timeoutInterval: 10))
        let json = try JSONSerialization.jsonObject(with: data) as? JSON
        guard let result = json?[top ? "toptracks" : "recenttracks"] as? JSON,
              let tracks = result["track"] as? [JSON] else { throw Problem("Check the Last.fm key and username for \(user).") }
        return tracks.compactMap {
            guard top || ($0["@attr"] as? JSON)?["nowplaying"] as? String == "true",
                  let name = $0["name"] as? String,
                  let artist = ($0["artist"] as? JSON)?[top ? "name" : "#text"] as? String else { return nil }
            return Song(title: name, artist: artist)
        }
    }
}
