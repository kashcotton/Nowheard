import SwiftUI

struct Preferences: Codable {
    var apple = true
    var username = ""
    var client = ""
    var friends = ""
    var playlists = [Playlist]()
    var mixID: String?
    var automatic = false
    var lastMix: Date?
    var recent = [Song]()
}

@MainActor
final class Model: ObservableObject {
    @Published var prefs: Preferences {
        didSet { UserDefaults.standard.set(try? JSONEncoder().encode(prefs), forKey: "settings") }
    }
    @Published var key = Vault.read("lastfm")
    @Published var current: Song?
    @Published var status = "Waiting for playback"
    @Published var message = ""
    @Published var relay = false {
        didSet {
            if !relay {
                relayed = nil
                playingURI = nil
                lastAttempt = .distantPast
            }
        }
    }
    @Published var busy = false
    @Published var connected: Bool
    @Published var generation = 0
    private var service: Service
    private var login: Login?
    private var playingURI: String?
    private var relayed: Song?
    private var firstSeen = Date()
    private var lastAttempt = Date.distantPast
    private var idle = 0

    init() {
        let stored = UserDefaults.standard.data(forKey: "settings")
        let settings = stored.flatMap { try? JSONDecoder().decode(Preferences.self, from: $0) } ?? Preferences()
        prefs = settings
        let refresh = Vault.read("spotify-" + settings.client)
        connected = !refresh.isEmpty
        service = Service(client: settings.client, refresh: refresh)
    }

    func connect(_ id: String) {
        let attempt = Login(client: id)
        login = attempt
        NSWorkspace.shared.open(attempt.url)
        message = "Finish signing in with Spotify in your browser."
    }

    func callback(_ url: URL) async {
        guard let attempt = login, !busy, !connected else { return }
        login = nil
        busy = true
        defer { busy = false }
        do {
            let next = Service(client: attempt.client, refresh: "")
            try await next.authorize(["grant_type": "authorization_code", "code": attempt.code(url),
                                      "redirect_uri": Login.redirect, "code_verifier": attempt.verifier])
            service = next
            prefs.client = attempt.client
            connected = true
            message = "Connected to Spotify."
            generation += 1
        } catch { message = error.localizedDescription }
    }

    func disconnect() {
        do {
            try Vault.save("spotify-" + prefs.client, "")
            service.invalidate()
            relay = false
            connected = false
            service = Service(client: "", refresh: "")
            prefs.automatic = false
            prefs.playlists = []
            prefs.mixID = nil
            prefs.lastMix = nil
            generation += 1
            message = "Disconnected. Existing Spotify playlists remain in your account."
        } catch { message = error.localizedDescription }
    }

    func save(apple: Bool, user: String, secret: String, friends: String) {
        do {
            try Vault.save("lastfm", secret)
            if prefs.apple != apple || prefs.username != user || prefs.friends != friends {
                prefs.automatic = false
                relay = false
            }
            key = secret
            prefs.apple = apple
            prefs.username = user
            prefs.friends = friends
            current = nil
            generation += 1
            message = "Saved."
        } catch { message = error.localizedDescription }
    }

    func listen() async {
        while !Task.isCancelled {
            do {
                let song: Song?
                if prefs.apple {
                    song = try MusicPlayer.current()
                } else {
                    guard !key.isEmpty, !prefs.username.isEmpty else { throw Problem("Set your Last.fm key and username in Accounts.") }
                    song = try await service.lastFM(prefs.username, key: key).first
                }
                try Task.checkCancellation()
                if song != current {
                    current = song
                    firstSeen = Date()
                    lastAttempt = .distantPast
                }
                status = song == nil ? "Nothing playing" : "Now playing"
                if let song, prefs.apple, Date().timeIntervalSince(firstSeen) >= 30, prefs.recent.first != song {
                    prefs.recent = [song] + prefs.recent.filter { $0 != song }.prefix(19)
                }
                if relay && connected {
                    try await mirror(song)
                } else {
                    playingURI = nil
                    relayed = nil
                }
            } catch {
                if Task.isCancelled { return }
                status = error.localizedDescription
            }
            try? await Task.sleep(for: .seconds(prefs.apple ? 3 : 8))
        }
    }

    private func mirror(_ song: Song?) async throws {
        if let song {
            idle = 0
            if relayed == song { status = "Sent to Spotify"; return }
            guard Date().timeIntervalSince(lastAttempt) > 60 else { status = "Waiting to retry Spotify"; return }
            lastAttempt = Date()
            guard let uri = try await service.match(song) else { throw Problem("No exact Spotify match.") }
            guard relay else { return }
            _ = try await service.api("me/player/play", "PUT", ["uris": [uri]])
            guard relay, !Task.isCancelled else { return }
            relayed = song
            playingURI = uri
            status = "Sent to Spotify"
        } else {
            idle += 1
            guard idle >= 3, let uri = playingURI else { return }
            let state = try await service.api("me/player")
            if relay, (state["item"] as? JSON)?["uri"] as? String == uri, state["is_playing"] as? Bool == true {
                _ = try await service.api("me/player/pause", "PUT")
            }
            playingURI = nil
            relayed = nil
        }
    }

    func refresh(_ ids: [String]) async {
        guard !busy, connected else { return }
        busy = true
        defer { busy = false }
        for id in ids {
            guard let i = prefs.playlists.firstIndex(where: { $0.id == id }) else { continue }
            do {
                let loaded = try await service.loadPlaylist(id)
                prefs.playlists[i] = loaded
            }
            catch { prefs.playlists[i].error = error.localizedDescription }
        }
    }

    func schedule() async {
        while !Task.isCancelled {
            if connected, !busy {
                await refresh(prefs.playlists.map(\.id))
                if prefs.automatic, Date().timeIntervalSince(prefs.lastMix ?? .distantPast) >= 21600 {
                    await updateMix()
                }
            }
            try? await Task.sleep(for: .seconds(3600))
        }
    }

    func updateMix() async {
        guard connected, !busy else { return }
        busy = true
        defer { busy = false }
        do {
            var lists = [[Song]]()
            var users = prefs.friends.split(separator: ",").map { $0.trimmingCharacters(in: .whitespaces) }.filter { !$0.isEmpty }
            guard users.count <= 4 else { throw Problem("Use up to four Last.fm friends.") }
            if prefs.apple {
                guard !prefs.recent.isEmpty else { throw Problem("Play a song in Music for at least 30 seconds first.") }
                lists.append(prefs.recent)
            } else { users.insert(prefs.username, at: 0) }
            for user in users {
                guard !key.isEmpty, !user.isEmpty else { throw Problem("Add Last.fm credentials in Accounts.") }
                let songs = try await service.lastFM(user, key: key, top: true)
                guard !songs.isEmpty else { throw Problem("No weekly tracks for \(user).") }
                lists.append(songs)
            }
            var uris = [String]()
            var included = Set<Song>()
            for song in weave(lists).prefix(30) {
                message = "Matching “\(song.title)” on Spotify…"
                if let uri = try await service.match(song) {
                    included.insert(song)
                    if !uris.contains(uri) { uris.append(uri) }
                }
                if uris.count == 20 { break }
                try await Task.sleep(for: .milliseconds(300))
            }
            guard !uris.isEmpty, lists.allSatisfy({ !included.isDisjoint(with: $0) }) else {
                throw Problem("Missing Spotify matches for a participant. Mix unchanged.")
            }
            let changed = try await service.publish(uris, to: prefs.mixID) { prefs.mixID = $0 }
            prefs.lastMix = Date()
            message = changed ? "Updated AirScrobble Mix with \(uris.count) songs." : "Mix is up to date."
        } catch { message = error.localizedDescription }
    }
}
