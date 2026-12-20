import Foundation

struct Song: Hashable, Codable {
    let title: String
    let artist: String
}

func playlistID(_ input: String) -> String? {
    let value = input.trimmingCharacters(in: .whitespacesAndNewlines)
    var id = value
    if value.hasPrefix("spotify:playlist:") {
        id = String(value.dropFirst("spotify:playlist:".count))
    } else if let url = URL(string: value), url.host == "open.spotify.com",
              url.pathComponents.dropLast().last == "playlist" {
        id = url.lastPathComponent
    }
    return id.range(of: "^[a-zA-Z0-9]{22}$", options: .regularExpression) == nil ? nil : id
}

func weave(_ lists: [[Song]]) -> [Song] {
    var seen = Set<Song>()
    return (0..<(lists.map(\.count).max() ?? 0)).flatMap { i in
        lists.compactMap { list -> Song? in
            guard i < list.count, seen.insert(list[i]).inserted else { return nil }
            return list[i]
        }
    }
}

import AppKit

@MainActor
enum MusicPlayer {
    static let script = NSAppleScript(source: """
    with timeout of 2 seconds
        tell application "Music"
            if player state is playing then
                set t to current track
                return {name of t, artist of t}
            end if
        end tell
    end timeout
    return {}
    """)

    static func current() throws -> Song? {
        guard !NSRunningApplication.runningApplications(withBundleIdentifier: "com.apple.Music").isEmpty else { return nil }
        var error: NSDictionary?
        let result = script?.executeAndReturnError(&error)
        guard error == nil, let result else {
            throw Problem("Cannot read Music. Check System Settings → Privacy & Security → Automation.")
        }
        guard let title = result.atIndex(1)?.stringValue, let artist = result.atIndex(2)?.stringValue,
              !title.isEmpty, !artist.isEmpty else { return nil }
        return Song(title: title, artist: artist)
    }
}

struct Playlist: Codable, Identifiable {
    let id: String
    var name = "Spotify playlist"
    var songs = [Song]()
    var checked: Date?
    var error: String?
}

extension Song {
    init?(spotify: JSON) {
        guard let name = spotify["name"] as? String,
              let artist = (spotify["artists"] as? [JSON])?.first?["name"] as? String else { return nil }
        self.init(title: name, artist: artist)
    }

    var appleSearch: URL {
        URL(string: "https://music.apple.com/search?" + formEncode(["term": artist + " " + title]))!
    }

    func matches(_ candidate: JSON) -> Bool {
        guard let name = candidate["name"] as? String, name.caseInsensitiveCompare(title) == .orderedSame,
              let artists = candidate["artists"] as? [JSON] else { return false }
        return artists.contains { ($0["name"] as? String)?.caseInsensitiveCompare(artist) == .orderedSame }
    }
}

extension Service {
    func loadPlaylist(_ id: String) async throws -> Playlist {
        let path = "playlists/" + id
        let info = try await api(path + "?fields=name")
        var playlist = Playlist(id: id)
        playlist.name = info["name"] as? String ?? playlist.name
        var offset = 0
        while true {
            let page = try await api(path + "/items?limit=50&offset=\(offset)")
            guard let items = page["items"] as? [JSON] else { throw Problem("Spotify withheld the track list.") }
            playlist.songs += items.compactMap { row in
                guard let track = (row["item"] ?? row["track"]) as? JSON else { return nil }
                return Song(spotify: track)
            }
            guard page["next"] is String else { break }
            guard !items.isEmpty, offset < 10000 else { throw Problem("Incomplete playlist.") }
            offset += items.count
        }
        playlist.checked = Date()
        return playlist
    }

    func match(_ song: Song) async throws -> String? {
        if let uri = matches[song] { return uri }
        let query = formEncode(["q": "track:\(song.title) artist:\(song.artist)", "type": "track", "limit": "5"])
        let response = try await api("search?" + query)
        guard let tracks = (response["tracks"] as? JSON)?["items"] as? [JSON] else { throw Problem("Invalid Spotify search response.") }
        let uri = tracks.first(where: song.matches)?["uri"] as? String
        if matches.count >= 500 { matches.removeAll() }
        matches[song] = uri
        return uri
    }
}

extension Service {
    // Persist a newly created ID before filling it so retries reuse the same playlist.
    func publish(_ uris: [String], to existingID: String?, created: (String) -> Void) async throws -> Bool {
        guard !uris.isEmpty else { throw Problem("No songs to publish.") }
        let id: String
        if let existingID {
            id = existingID
            let page = try await api("playlists/\(id)/items?limit=50")
            guard let rows = page["items"] as? [JSON] else {
                throw Problem("Cannot check existing songs. Mix unchanged.")
            }
            let existing = rows.compactMap { (($0["item"] ?? $0["track"]) as? JSON)?["uri"] as? String }
            if existing == uris, rows.count == uris.count, !(page["next"] is String) { return false }
        } else {
            let result = try await api("me/playlists", "POST", ["name": "AirScrobble Mix", "public": false])
            guard let newID = result["id"] as? String, playlistID(newID) == newID else {
                throw Problem("Could not read the new playlist ID.")
            }
            id = newID
            created(id)
        }
        _ = try await api("playlists/\(id)/items", "PUT", ["uris": uris])
        return true
    }
}
