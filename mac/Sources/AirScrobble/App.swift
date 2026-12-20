import SwiftUI

@main
struct AirScrobbleApp: App {
    @StateObject private var model = Model()
    var body: some Scene {
        Window("AirScrobble", id: "main") {
            Dashboard(model: model)
                .frame(minWidth: 570, minHeight: 510)
                .task(id: model.generation) { await model.listen() }
                .task(id: model.connected) { await model.schedule() }
                .onOpenURL { url in Task { await model.callback(url) } }
        }.defaultSize(width: 650, height: 600)
    }
}

struct Dashboard: View {
    @ObservedObject var model: Model
    @State private var input = ""
    @State private var apple = true
    @State private var username = ""
    @State private var key = ""
    @State private var friends = ""
    @State private var client = ""

    var body: some View {
        VStack(spacing: 14) {
            HStack {
                Image(systemName: "waveform.circle.fill").font(.system(size: 40)).foregroundStyle(.teal)
                VStack(alignment: .leading) {
                    Text(model.current?.title ?? "AirScrobble").font(.title2.bold())
                    Text(model.current?.artist ?? (model.prefs.apple ? "Apple Music" : "Last.fm"))
                }.lineLimit(1)
                Spacer()
                Text(model.status).foregroundStyle(.secondary).frame(maxWidth: 240, alignment: .trailing)
            }
            TabView {
                listening.tabItem { Label("Listening", systemImage: "headphones") }
                playlists.tabItem { Label("Blends", systemImage: "music.note.list") }
                mix.tabItem { Label("Shared mix", systemImage: "person.2") }
                accounts.tabItem { Label("Accounts", systemImage: "gear") }
            }
            HStack {
                if model.busy { ProgressView().controlSize(.small) }
                Text(model.message).textSelection(.enabled)
                Spacer()
                Label(model.connected ? "Spotify connected" : "Spotify offline", systemImage: "circle.fill")
                    .foregroundStyle(model.connected ? Color.green : Color.secondary)
            }.font(.callout)
        }.padding(20).onAppear {
            apple = model.prefs.apple
            username = model.prefs.username
            key = model.key
            friends = model.prefs.friends
            client = model.prefs.client
        }
    }

    var listening: some View {
        Form {
            Section("Spotify Connect") {
                Toggle("Play matching songs on my active Spotify device", isOn: $model.relay)
                    .disabled(!model.connected)
                Text("Requires Premium. Replaces playback and may be audible. Disable Spotify scrobbling when using Last.fm as the source. Turning this off leaves playback alone.")
                    .foregroundStyle(.secondary)
            }
            if model.prefs.apple {
                Section("Recent Apple Music tracks") {
                    Text("After 30 seconds of playback, up to 20 distinct songs are saved on this Mac.")
                    ForEach(model.prefs.recent, id: \.self) { song in
                        LabeledContent(song.title, value: song.artist)
                    }
                    Button("Clear history") { model.prefs.recent = [] }.disabled(model.busy)
                }
            } else {
                Text("The shared mix uses your weekly Last.fm top tracks.")
            }
        }.formStyle(.grouped)
    }

    var playlists: some View {
        Form {
            Section("Import from Spotify") {
                Text("Paste a playlist link after joining the Blend in Spotify. Spotify may restrict personalized tracks. Saved links refresh hourly.")
                HStack {
                    TextField("Playlist URL or URI", text: $input)
                    Button("Import") {
                        guard let id = playlistID(input) else { model.message = "Use a Spotify playlist link, not an invitation."; return }
                        if !model.prefs.playlists.contains(where: { $0.id == id }) {
                            model.prefs.playlists.append(Playlist(id: id))
                        }
                        input = ""
                        Task { await model.refresh([id]) }
                    }.disabled(!model.connected || model.busy)
                }
            }
            ForEach(model.prefs.playlists) { list in
                Section {
                    HStack {
                        Link(list.name, destination: spotifyURL(list.id))
                        Spacer()
                        Button("Refresh") { Task { await model.refresh([list.id]) } }.disabled(model.busy)
                        Button("Remove") { model.prefs.playlists.removeAll { $0.id == list.id } }.disabled(model.busy)
                    }
                    if let error = list.error { Text(error).foregroundStyle(.orange) }
                    if let date = list.checked {
                        DisclosureGroup("\(list.songs.count) songs · Last loaded \(date.formatted())") {
                            ForEach(Array(list.songs.enumerated()), id: \.offset) { _, song in
                                HStack {
                                    Text(song.title + " — " + song.artist)
                                    Spacer()
                                    Link("Find in Apple Music", destination: song.appleSearch)
                                }
                            }
                        }
                    }
                }
            }
        }.formStyle(.grouped)
    }

    var mix: some View {
        Form {
            Section("AirScrobble Mix") {
                Text("Create a separate private Spotify playlist with up to 20 matches from your \(model.prefs.apple ? "recent Apple Music plays" : "weekly Last.fm favorites"). Add friends’ Last.fm usernames in Accounts to mix in their weekly favorites.")
                Text("Each update replaces all songs, including manual edits. Invite listeners from Spotify. Everyone with access can see the selections. Spotify controls official Blends.")
                if let id = model.prefs.mixID { Link("Open mix in Spotify", destination: spotifyURL(id)) }
                if let date = model.prefs.lastMix { LabeledContent("Last checked", value: date.formatted()) }
                Button(model.prefs.mixID == nil ? "Create private mix" : "Update mix now") {
                    Task { await model.updateMix() }
                }.disabled(!model.connected || model.busy)
                Toggle("Update every six hours while running", isOn: $model.prefs.automatic)
                    .disabled(model.prefs.mixID == nil || model.busy)
            }
        }.formStyle(.grouped)
    }

    var accounts: some View {
        Form {
            Section("Listening source") {
                Picker("Source", selection: $apple) {
                    Text("Apple Music on this Mac").tag(true)
                    Text("Last.fm").tag(false)
                }
                TextField("Last.fm username", text: $username)
                SecureField("Last.fm API key", text: $key)
                TextField("Friends on Last.fm", text: $friends, prompt: Text("Comma-separated, optional"))
                Text("A Last.fm key is required for friends or the Last.fm source. Changing sources or participants turns off automatic sharing.")
                Button("Save settings") { model.save(apple: apple, user: username, secret: key, friends: friends) }
            }
            Section("Spotify") {
                if model.connected {
                    Button("Disconnect and clear imports") { model.disconnect() }
                } else {
                    Link("Register a Spotify app", destination: URL(string: "https://developer.spotify.com/dashboard")!)
                    LabeledContent("Redirect URI") { Text(Login.redirect).textSelection(.enabled) }
                    TextField("Client ID", text: $client)
                    Button("Connect Spotify") { model.connect(client.trimmingCharacters(in: .whitespaces)) }
                        .disabled(client.isEmpty)
                }
            }
        }.formStyle(.grouped).disabled(model.busy)
    }

    func spotifyURL(_ id: String) -> URL { URL(string: "https://open.spotify.com/playlist/" + id)! }
}
