import SwiftUI
import BackgroundTasks

final class AppDelegate: NSObject, UIApplicationDelegate {
    func application(_ application: UIApplication, didFinishLaunchingWithOptions launchOptions: [UIApplication.LaunchOptionsKey: Any]? = nil) -> Bool {
        BGTaskScheduler.shared.register(forTaskWithIdentifier: "family.huckaby.photos.backup", using: nil) { task in
            let work = Task { @MainActor in
                let engine = BackupEngine.shared
                await engine.run()
                task.setTaskCompleted(success: engine.connected)
            }
            task.expirationHandler = { work.cancel(); Task { @MainActor in BackupEngine.shared.stop() } }
        }
        return true
    }
    func application(_ application: UIApplication, handleEventsForBackgroundURLSession identifier: String, completionHandler: @escaping () -> Void) {
        BackgroundTransfers.shared.eventsFinished = completionHandler
        _ = BackgroundTransfers.shared.session
    }
}
@main struct PhotosApp: App {
    @UIApplicationDelegateAdaptor(AppDelegate.self) var delegate
    @StateObject private var engine = BackupEngine.shared
    @Environment(\.scenePhase) private var phase
    var body: some Scene {
        WindowGroup {
            ContentView(engine: engine)
                .task { await engine.run() }
                .onChange(of: phase) { _, value in if value == .active { Task { await engine.run() } } else if value == .background { engine.schedule() } }
        }
    }
}
struct ContentView: View {
    @ObservedObject var engine: BackupEngine
    @State private var server = ""
    @State private var email = ""
    @State private var password = ""
    @State private var error = ""
    @State private var connecting = false
    var body: some View {
        NavigationStack {
            List {
                if engine.api == nil {
                    Section("Connect to your private server") {
                        TextField("https://photos.huckaby.family", text: $server).keyboardType(.URL).textInputAutocapitalization(.never).autocorrectionDisabled()
                        TextField("Email", text: $email).keyboardType(.emailAddress).textContentType(.username).textInputAutocapitalization(.never)
                        SecureField("Password", text: $password).textContentType(.password)
                        Button(connecting ? "Connecting…" : "Connect") {
                            connecting = true
                            Task {
                                do { try await engine.signIn(server: server, email: email, password: password); password = ""; await engine.authorize() }
                                catch let failure { error = failure.localizedDescription }
                                connecting = false
                            }
                        }.disabled(connecting)
                    }
                } else {
                    Section("Backup status") {
                        Label(engine.connected ? "Private server reachable" : "Waiting for your private connection", systemImage: engine.connected ? "checkmark.shield" : "network.slash")
                        LabeledContent("Stored on server", value: "\(engine.stored)")
                        LabeledContent("Pending", value: "\(engine.pending)")
                        if let date = engine.ledger?.data.lastContact { LabeledContent("Last server contact", value: date.formatted()) }
                        Text(engine.message).font(.footnote).foregroundStyle(.secondary)
                        if engine.busy { ProgressView() }
                        Button("Check & back up now") { Task { await engine.authorize() } }.disabled(engine.busy)
                    }
                    Section("Destination") {
                        Text(engine.server).font(.footnote)
                        if !engine.libraries.isEmpty {
                            Picker("Library", selection: Binding(get: { engine.library }, set: { engine.library = $0 })) {
                                ForEach(engine.libraries) { Text($0.name).tag($0.id) }
                            }.disabled(engine.busy || (engine.ledger?.data.items.isEmpty == false))
                        }
                        Button("Renew server sign-in") {
                            server = engine.server
                            email = UserDefaults.standard.string(forKey: "email") ?? ""
                            Credentials.clear()
                            engine.connected = false
                            engine.objectWillChange.send()
                        }.disabled(engine.busy)
                    }
                    Section("Recent activity") {
                        ForEach(Array((engine.ledger?.data.items.values ?? Dictionary<String, BackupItem>().values)).sorted { $0.capturedAt > $1.capturedAt }.prefix(30)) { item in
                            VStack(alignment: .leading, spacing: 4) {
                                HStack { Image(systemName: item.mediaType == "video" ? "video" : "photo"); Text(item.capturedAt.prefix(10)); Spacer(); Text(item.state).font(.caption).foregroundStyle(.secondary) }
                                if let error = item.error { Text(error).font(.caption).foregroundStyle(.orange) }
                            }
                        }
                    }
                    Section("Know what is protected") {
                        Text("Stored on server does not mean independently backed up. Phone deletions never delete server copies. Server-deleted items do not automatically upload again.").font(.footnote)
                        Text("Enable your VPN to reach the private server. iOS decides when background work runs; opening Photos starts a fresh check.").font(.footnote).foregroundStyle(.secondary)
                        Link("Open web gallery", destination: URL(string: engine.server)!)
                    }
                }
                if !error.isEmpty { Section { Text(error).foregroundStyle(.red) } }
            }
            .navigationTitle("photos").tint(Color(red: 0.24, green: 0.4, blue: 0.31))
        }
    }
}
