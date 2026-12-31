import Foundation
import Security

/// The sign-in this device holds: the server's cookies and the token that proves a change came from this app.
public struct Credentials: Codable, Equatable, Sendable {
    public struct Cookie: Codable, Equatable, Sendable {
        public var value: String
        public var expires: Date?
    }

    public var cookies: [String: Cookie]
    public var csrfToken: String?

    public init(cookies: [String: Cookie] = [:], csrfToken: String? = nil) {
        self.cookies = cookies
        self.csrfToken = csrfToken
    }

    public var isEmpty: Bool { cookies.isEmpty && csrfToken == nil }
}

public protocol CredentialStore: Sendable {
    func load() -> Credentials?
    func save(_ credentials: Credentials?) throws
}

public final class MemoryCredentialStore: CredentialStore, @unchecked Sendable {
    private let lock = NSLock()
    private var credentials: Credentials?

    public init(_ credentials: Credentials? = nil) { self.credentials = credentials }
    public func load() -> Credentials? { lock.withLock { credentials } }
    public func save(_ credentials: Credentials?) { lock.withLock { self.credentials = credentials } }
}

/// Keeps the sign-in in the Keychain of this device only: not in backups, iCloud Keychain or a new phone.
public struct KeychainCredentialStore: CredentialStore {
    public struct Failure: Error, LocalizedError, Equatable {
        public let status: OSStatus
        public var errorDescription: String? { "This device couldn't save your sign-in (Keychain error \(status)). You may need to sign in again next time." }
    }

    private let service: String
    private let account: String

    /// The server is part of the name, so a test build can never send its sign-in to production or the reverse.
    public init(service: String, server: URL) {
        self.service = service
        account = server.absoluteString
    }

    public func load() -> Credentials? {
        for modern in [true, false] {
            var query = base(modern: modern)
            query[kSecReturnData] = true
            query[kSecMatchLimit] = kSecMatchLimitOne
            var found: CFTypeRef?
            if SecItemCopyMatching(query as CFDictionary, &found) == errSecSuccess, let data = found as? Data {
                return try? JSONDecoder().decode(Credentials.self, from: data)
            }
        }
        return nil
    }

    public func save(_ credentials: Credentials?) throws {
        guard let credentials, !credentials.isEmpty else {
            for modern in [true, false] { SecItemDelete(base(modern: modern) as CFDictionary) }
            return
        }
        let data = try JSONEncoder().encode(credentials)
        var status = write(data, modern: true)
        #if os(macOS)
        // A copy built without a developer team can't use the app-only Keychain. The login Keychain is encrypted too.
        if status == errSecMissingEntitlement { status = write(data, modern: false) }
        #endif
        guard status == errSecSuccess else { throw Failure(status: status) }
    }

    private func write(_ data: Data, modern: Bool) -> OSStatus {
        let values: [CFString: Any] = [kSecValueData: data, kSecAttrAccessible: kSecAttrAccessibleAfterFirstUnlockThisDeviceOnly]
        let query = base(modern: modern)
        let updated = SecItemUpdate(query as CFDictionary, (modern ? values : [kSecValueData: data]) as CFDictionary)
        guard updated == errSecItemNotFound else { return updated }
        return SecItemAdd(query.merging(modern ? values : [kSecValueData: data]) { $1 } as CFDictionary, nil)
    }

    private func base(modern: Bool) -> [CFString: Any] {
        var query: [CFString: Any] = [kSecClass: kSecClassGenericPassword, kSecAttrService: service, kSecAttrAccount: account]
        #if os(macOS)
        if modern { query[kSecUseDataProtectionKeychain] = true }
        #endif
        return query
    }
}
