import Foundation
import Security

enum PhotoError: LocalizedError {
    case message(String)
    var errorDescription: String? { if case .message(let value) = self { return value }; return nil }
}
struct Library: Codable, Identifiable { let id: String; let name: String }
struct UploadResource: Codable {
    var name: String; var role: String; var mime: String; var size: Int64; var sha256: String
    var file: String
    var manifest: [String: Any] { ["name": name, "role": role, "mime": mime, "size": size, "sha256": sha256] }
}
struct UploadSession: Codable {
    struct Upload: Codable { let id: String; let name: String; let size: Int64; var offset: Int64; var status: String? }
    let id: String; let version: Int; let uploads: [Upload]
}
struct UploadStatus: Codable { let offset: Int64; let size: Int64; let status: String }
struct ReconcileResponse: Codable {
    struct Item: Codable { let local_id: String; let state: String; let asset_id: String? }
    let items: [Item]
}
enum Credentials {
    static let service = "family.huckaby.photos"
    static func set(_ value: String) throws {
        let query: [String: Any] = [kSecClass as String: kSecClassGenericPassword,
            kSecAttrService as String: service, kSecAttrAccount as String: "device-token"]
        SecItemDelete(query as CFDictionary)
        var item = query
        item[kSecValueData as String] = Data(value.utf8)
        item[kSecAttrAccessible as String] = kSecAttrAccessibleAfterFirstUnlockThisDeviceOnly
        guard SecItemAdd(item as CFDictionary, nil) == errSecSuccess else { throw PhotoError.message("Cannot save credentials") }
    }
    static func get() -> String? {
        let query: [String: Any] = [kSecClass as String: kSecClassGenericPassword,
            kSecAttrService as String: service, kSecAttrAccount as String: "device-token",
            kSecReturnData as String: true, kSecMatchLimit as String: kSecMatchLimitOne]
        var item: CFTypeRef?
        guard SecItemCopyMatching(query as CFDictionary, &item) == errSecSuccess, let data = item as? Data else { return nil }
        return String(data: data, encoding: .utf8)
    }
    static func clear() {
        SecItemDelete([kSecClass as String: kSecClassGenericPassword, kSecAttrService as String: service] as CFDictionary)
    }
}
struct PhotoAPI {
    let base: URL
    let token: String?
    static func validate(_ string: String) throws -> URL {
        guard let url = URL(string: string), url.scheme == "https", url.host != nil,
              url.user == nil, url.password == nil, url.query == nil, url.fragment == nil,
              url.path.isEmpty || url.path == "/" else {
            throw PhotoError.message("Enter a private HTTPS server origin, such as https://photos.huckaby.family")
        }
        return url
    }
    func request<T: Decodable>(_ path: String, method: String = "GET", json: [String: Any]? = nil) async throws -> T {
        var request = URLRequest(url: base.appendingPathComponent("api/v1" + path))
        request.httpMethod = method; request.timeoutInterval = 20
        if let token { request.setValue("Bearer \(token)", forHTTPHeaderField: "Authorization") }
        if let json {
            request.httpBody = try JSONSerialization.data(withJSONObject: json)
            request.setValue("application/json", forHTTPHeaderField: "Content-Type")
        }
        let (data, response) = try await URLSession.shared.data(for: request)
        guard let http = response as? HTTPURLResponse else { throw PhotoError.message("Invalid server response") }
        guard (200..<300).contains(http.statusCode) else {
            let message = (try? JSONSerialization.jsonObject(with: data) as? [String: String])?["error"]
            throw PhotoError.message(message ?? "Server returned \(http.statusCode)")
        }
        return try JSONDecoder().decode(T.self, from: data)
    }
}
