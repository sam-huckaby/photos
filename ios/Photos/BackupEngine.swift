import Foundation
import Photos
import AVFoundation
import CryptoKit
import Network
import BackgroundTasks
import UIKit
import Combine

@MainActor final class BackupEngine: NSObject, ObservableObject, PHPhotoLibraryChangeObserver {
    static let shared = BackupEngine()
    @Published var message = "Connect to your private server to begin."
    @Published var busy = false
    @Published var ledger: UploadLedger?
    @Published var libraries: [Library] = []
    @Published var connected = false
    @Published var permission: PHAuthorizationStatus = .notDetermined
    var server: String { get { UserDefaults.standard.string(forKey: "server") ?? "" } set { UserDefaults.standard.set(newValue, forKey: "server") } }
    var library: String { get { UserDefaults.standard.string(forKey: "library") ?? "" } set { UserDefaults.standard.set(newValue, forKey: "library") } }
    private let monitor = NWPathMonitor()
    private var cancelled = false
    var api: PhotoAPI? { guard let base = try? PhotoAPI.validate(server), let token = Credentials.get() else { return nil }; return PhotoAPI(base: base, token: token) }
    var pending: Int { ledger?.data.items.values.filter { !["stored", "server-deleted", "inaccessible"].contains($0.state) }.count ?? 0 }
    var stored: Int { ledger?.data.items.values.filter { $0.state == "stored" }.count ?? 0 }
    override init() {
        super.init()
        do { ledger = try UploadLedger() } catch { message = "Cannot open upload ledger: \(error.localizedDescription)" }
        PHPhotoLibrary.shared().register(self)
        monitor.pathUpdateHandler = { [weak self] path in
            if path.status == .satisfied { Task { @MainActor in await self?.run() } }
        }
        monitor.start(queue: DispatchQueue(label: "photos.connectivity"))
        BackgroundTransfers.shared.transferFinished = { [weak self] in Task { @MainActor in await self?.run() } }
    }
    nonisolated func photoLibraryDidChange(_ changeInstance: PHChange) {
        Task { @MainActor in await run() }
    }
    func signIn(server: String, email: String, password: String) async throws {
        let base = try PhotoAPI.validate(server)
        struct Login: Decodable { let token: String }
        let result: Login = try await PhotoAPI(base: base, token: nil).request("/auth/login", method: "POST",
            json: ["email": email, "password": password, "device_name": "iPhone · \(UIDevice.current.name)"])
        // Account/server switching must not reuse another account's device-item mappings.
        if self.server != server || UserDefaults.standard.string(forKey: "email") != email {
            if let ledger, !ledger.data.items.isEmpty {
                throw PhotoError.message("This installation already has a backup ledger. Use the same account, or explicitly reset app data before switching.")
            }
        }
        try Credentials.set(result.token); self.server = server
        UserDefaults.standard.set(email, forKey: "email")
        libraries = try await PhotoAPI(base: base, token: result.token).request("/libraries")
        if !libraries.contains(where: { $0.id == library }) { library = libraries.first?.id ?? "" }
        connected = true
    }
    func authorize() async {
        permission = await PHPhotoLibrary.requestAuthorization(for: .readWrite)
        await run()
    }
    func schedule() {
        let request = BGProcessingTaskRequest(identifier: "family.huckaby.photos.backup")
        request.requiresNetworkConnectivity = true
        request.earliestBeginDate = Date(timeIntervalSinceNow: 15 * 60)
        try? BGTaskScheduler.shared.submit(request)
    }
    func stop() { cancelled = true }
    func run() async {
        guard !busy, let ledger else { return }
        busy = true; cancelled = false; defer { busy = false; objectWillChange.send(); schedule() }
        do {
            // Discover locally even while VPN/server connectivity is unavailable.
            permission = PHPhotoLibrary.authorizationStatus(for: .readWrite)
            if [.authorized, .limited].contains(permission) { try discover(ledger) }
            guard let api, !library.isEmpty else { return }
            struct Health: Decodable { let status: String }
            let _: Health = try await api.request("/health")
            connected = true; try ledger.contact()
            libraries = try await api.request("/libraries")
            if await BackgroundTransfers.shared.hasActiveTasks() { message = "A background transfer is in progress."; return }
            if ![.authorized, .limited].contains(permission) { message = "Allow photo access to discover items for backup."; return }
            let candidates = ledger.data.items.values.filter { !["server-deleted", "inaccessible"].contains($0.state) }.sorted(by: { $0.capturedAt < $1.capturedAt })
            var remoteStates: [String: ReconcileResponse.Item] = [:]
            for start in stride(from: 0, to: candidates.count, by: 500) {
                let batch = candidates[start..<min(start + 500, candidates.count)]
                let response: ReconcileResponse = try await api.request("/device-items/reconcile", method: "POST", json: [
                    "library_id": library, "device_id": ledger.data.deviceID,
                    "items": batch.map { ["local_id": $0.id, "fingerprint": $0.fingerprint] }])
                for remote in response.items { remoteStates[remote.local_id] = remote }
            }
            for item in candidates {
                if cancelled || Task.isCancelled { break }
                guard let remote = remoteStates[item.id] else { throw PhotoError.message("Missing reconciliation result") }
                do { try await backup(item, remote: remote, ledger: ledger, api: api) }
                catch {
                    var failed = ledger.data.items[item.id] ?? item
                    failed.error = error.localizedDescription; failed.state = "pending"; try ledger.save(failed)
                    throw error
                }
            }
            message = pending == 0 ? "All accessible items are stored on your server." : "\(pending) items waiting."
        } catch {
            connected = false
            message = "\(error.localizedDescription). Pending items are saved and will retry when the server is reachable."
        }
    }
    private func discover(_ ledger: UploadLedger) throws {
        let result = PHAsset.fetchAssets(with: nil)
        var accessible = Set<String>()
        var discovered: [PHAsset] = []
        var updates: [BackupItem] = []
        result.enumerateObjects { asset, _, _ in discovered.append(asset) }
        for asset in discovered {
            accessible.insert(asset.localIdentifier)
            let fingerprint = "\(asset.modificationDate?.timeIntervalSince1970 ?? 0):\(asset.pixelWidth):\(asset.pixelHeight):\(asset.duration)"
            let old = ledger.data.items[asset.localIdentifier]
            if old?.fingerprint == fingerprint {
                if var old, old.state == "inaccessible" { old.state = "pending"; updates.append(old) }
                continue
            }
            // A server-deleted item remains suppressed even if subsequently edited.
            if old?.state == "server-deleted" { continue }
            // Finish the already-declared rendition before observing a subsequent edit.
            if old?.session != nil && old?.state == "pending" { continue }
            if let old { for resource in old.resources { try? FileManager.default.removeItem(atPath: resource.file) } }
            let type = asset.mediaType == .video ? "video" : asset.mediaSubtypes.contains(.photoLive) ? "live" : "photo"
            let item = BackupItem(id: asset.localIdentifier, fingerprint: fingerprint,
                capturedAt: ISO8601DateFormatter().string(from: asset.creationDate ?? Date()), mediaType: type)
            updates.append(item)
        }
        for var item in ledger.data.items.values where !accessible.contains(item.id) && !["stored", "server-deleted"].contains(item.state) {
            if !item.resources.isEmpty && item.resources.allSatisfy({ FileManager.default.fileExists(atPath: $0.file) }) { continue }
            item.state = "inaccessible"; item.error = "Removed or outside current photo permissions before verified backup"; updates.append(item)
        }
        try ledger.merge(updates)
    }
    private func backup(_ original: BackupItem, remote: ReconcileResponse.Item, ledger: UploadLedger, api: PhotoAPI) async throws {
        var item = ledger.data.items[original.id] ?? original
        if remote.state == "deleted" { item.state = "server-deleted"; item.error = nil; try ledger.save(item); cleanup(item); return }
        if remote.state == "stored" { if item.state != "stored" || item.error != nil { item.state = "stored"; item.error = nil; try ledger.save(item); cleanup(item) }; return }
        if item.resources.isEmpty || item.resources.contains(where: { !FileManager.default.fileExists(atPath: $0.file) }) {
            guard let asset = PHAsset.fetchAssets(withLocalIdentifiers: [item.id], options: nil).firstObject else { throw PhotoError.message("Photo is no longer accessible") }
            message = "Preparing a \(item.mediaType), including iCloud download if needed…"
            let exportDirectory = ledger.directory.appendingPathComponent("export-\(UUID().uuidString)")
            try FileManager.default.createDirectory(at: exportDirectory, withIntermediateDirectories: true)
            do { item.resources = try await export(asset, type: item.mediaType, root: exportDirectory) }
            catch { try? FileManager.default.removeItem(at: exportDirectory); throw error }
            try ledger.save(item)
        }
        if item.session == nil {
            var payload: [String: Any] = ["resources": item.resources.map(\.manifest),
                "device_id": ledger.data.deviceID, "local_id": item.id, "fingerprint": item.fingerprint]
            if remote.state == "changed", let asset = remote.asset_id {
                item.session = try await api.request("/assets/\(asset)/versions", method: "POST", json: payload)
            } else {
                payload["library_id"] = library; payload["media_type"] = item.mediaType
                payload["name"] = item.resources.first?.name ?? "Photo"; payload["captured_at"] = item.capturedAt
                item.session = try await api.request("/assets", method: "POST", json: payload)
            }
            try ledger.save(item)
        }
        guard let session = item.session else { return }
        for upload in session.uploads {
            guard let resource = item.resources.first(where: { $0.name == upload.name }) else { throw PhotoError.message("Upload manifest differs from exported resources") }
            var state: UploadStatus = try await api.request("/uploads/\(upload.id)")
            if state.status == "verified" { continue }
            while state.offset < resource.size {
                if cancelled || Task.isCancelled { return }
                let handle = try FileHandle(forReadingFrom: URL(fileURLWithPath: resource.file))
                try handle.seek(toOffset: UInt64(state.offset))
                let chunk = try handle.read(upToCount: Int(min(4 * 1024 * 1024, resource.size - state.offset))) ?? Data()
                try handle.close()
                guard !chunk.isEmpty else { throw PhotoError.message("Export file truncated") }
                let chunkFile = ledger.directory.appendingPathComponent("chunk-\(UUID().uuidString)")
                try chunk.write(to: chunkFile, options: [.atomic, .completeFileProtectionUntilFirstUserAuthentication])
                var request = URLRequest(url: api.base.appendingPathComponent("api/v1/uploads/\(upload.id)"))
                request.httpMethod = "PATCH"; request.setValue("Bearer \(api.token ?? "")", forHTTPHeaderField: "Authorization")
                request.setValue("\(state.offset)", forHTTPHeaderField: "Upload-Offset")
                request.setValue("application/octet-stream", forHTTPHeaderField: "Content-Type")
                message = "Uploading \(resource.name) · \(Int(Double(state.offset) / Double(resource.size) * 100))%"
                try await BackgroundTransfers.shared.upload(request: request, file: chunkFile)
                state = try await api.request("/uploads/\(upload.id)")
            }
            struct Complete: Decodable { let status: String }
            let _: Complete = try await api.request("/uploads/\(upload.id)/complete", method: "POST")
        }
        struct Finalized: Decodable { let status: String }
        let _: Finalized = try await api.request("/assets/\(session.id)/finalize", method: "POST", json: ["version": session.version])
        item.state = "stored"; item.error = nil; try ledger.save(item); cleanup(item); objectWillChange.send()
    }
    private func cleanup(_ item: BackupItem) { for resource in item.resources { try? FileManager.default.removeItem(atPath: resource.file) } }
    private func resource(_ url: URL, name: String, role: String, mime: String) throws -> UploadResource {
        let handle = try FileHandle(forReadingFrom: url); defer { try? handle.close() }
        var hash = SHA256()
        while let data = try handle.read(upToCount: 1024 * 1024), !data.isEmpty { hash.update(data: data) }
        let size = (try FileManager.default.attributesOfItem(atPath: url.path)[.size] as? NSNumber)?.int64Value ?? 0
        return UploadResource(name: name, role: role, mime: mime, size: size, sha256: hash.finalize().map { String(format: "%02x", $0) }.joined(), file: url.path)
    }
    private func export(_ asset: PHAsset, type: String, root: URL) async throws -> [UploadResource] {
        let free = try root.resourceValues(forKeys: [.volumeAvailableCapacityForImportantUsageKey]).volumeAvailableCapacityForImportantUsage ?? 0
        guard free > 1024 * 1024 * 1024 else { throw PhotoError.message("Keep at least 1 GiB free on this device for exports") }
        if type == "live" {
            let options = PHLivePhotoRequestOptions(); options.version = .current; options.isNetworkAccessAllowed = true; options.deliveryMode = .highQualityFormat
            let live: PHLivePhoto = try await withCheckedThrowingContinuation { continuation in
                PHImageManager.default().requestLivePhoto(for: asset, targetSize: PHImageManagerMaximumSize, contentMode: .default, options: options) { photo, info in
                    if (info?[PHImageResultIsDegradedKey] as? Bool) == true { return }
                    if let photo { continuation.resume(returning: photo) }
                    else { continuation.resume(throwing: PhotoError.message("Cannot export the current complete Live Photo")) }
                }
            }
            let resources = PHAssetResource.assetResources(for: live)
            guard let still = resources.first(where: { [.photo, .fullSizePhoto].contains($0.type) }),
                  let motion = resources.first(where: { [.pairedVideo, .fullSizePairedVideo].contains($0.type) }) else {
                throw PhotoError.message("Current Live Photo is missing its still or motion resource")
            }
            var exported: [UploadResource] = []
            for (r, role, mime) in [(still, "still", still.uniformTypeIdentifier.contains("heic") ? "image/heic" : "image/jpeg"), (motion, "motion", "video/quicktime")] {
                let path = root.appendingPathComponent(UUID().uuidString)
                let options = PHAssetResourceRequestOptions(); options.isNetworkAccessAllowed = true
                try await withCheckedThrowingContinuation { (continuation: CheckedContinuation<Void, Error>) in
                    PHAssetResourceManager.default().writeData(for: r, toFile: path, options: options) { error in
                        if let error { continuation.resume(throwing: error) } else { continuation.resume() }
                    }
                }
                exported.append(try resource(path, name: r.originalFilename, role: role, mime: mime))
            }
            return exported
        }
        if type == "video" {
            let options = PHVideoRequestOptions(); options.version = .current; options.deliveryMode = .highQualityFormat; options.isNetworkAccessAllowed = true
            let video: AVAsset = try await withCheckedThrowingContinuation { continuation in
                PHImageManager.default().requestAVAsset(forVideo: asset, options: options) { video, _, _ in
                    if let video { continuation.resume(returning: video) } else { continuation.resume(throwing: PhotoError.message("Video export unavailable")) }
                }
            }
            let url = root.appendingPathComponent("\(UUID().uuidString).mov")
            guard let exporter = AVAssetExportSession(asset: video, presetName: AVAssetExportPresetHighestQuality) else { throw PhotoError.message("No video exporter") }
            exporter.outputURL = url; exporter.outputFileType = .mov
            await withCheckedContinuation { (continuation: CheckedContinuation<Void, Never>) in exporter.exportAsynchronously { continuation.resume() } }
            guard exporter.status == .completed else { throw exporter.error ?? PhotoError.message("Video export failed") }
            return [try resource(url, name: "video-\(Int(asset.creationDate?.timeIntervalSince1970 ?? 0)).mov", role: "video", mime: "video/quicktime")]
        }
        let options = PHImageRequestOptions(); options.version = .current; options.isNetworkAccessAllowed = true; options.deliveryMode = .highQualityFormat
        let result: (Data, String) = try await withCheckedThrowingContinuation { continuation in
            PHImageManager.default().requestImageDataAndOrientation(for: asset, options: options) { data, type, _, info in
                if (info?[PHImageResultIsDegradedKey] as? Bool) == true { return }
                if let data { continuation.resume(returning: (data, type ?? "public.jpeg")) }
                else { continuation.resume(throwing: PhotoError.message("Current photo rendition unavailable")) }
            }
        }
        let heic = result.1.contains("heic") || result.1.contains("heif")
        let png = result.1.contains("png")
        let ext = heic ? "heic" : png ? "png" : "jpg"
        let url = root.appendingPathComponent("\(UUID().uuidString).\(ext)")
        try result.0.write(to: url, options: [.atomic, .completeFileProtectionUntilFirstUserAuthentication])
        return [try resource(url, name: "photo-\(Int(asset.creationDate?.timeIntervalSince1970 ?? 0)).\(ext)", role: "still", mime: heic ? "image/heic" : png ? "image/png" : "image/jpeg")]
    }
}
