import Foundation
import GluonsKit
#if canImport(UIKit)
import UIKit
#endif

/// What was fixed when this copy was built.
enum Build {
    private static func info(_ key: String) -> String? { (Bundle.main.object(forInfoDictionaryKey: key) as? String).flatMap { $0.isEmpty ? nil : $0 } }

    static var version: String { "\(info("CFBundleShortVersionString") ?? "0") (\(info("CFBundleVersion") ?? "0"))" }
    static var isSignedByTeam: Bool { info("GluonsTeamID") != nil }
    /// Apple keeps test and released alerts apart. The server has to use the side this copy was signed for.
    static var pushEnvironment: String { info("GluonsPushEnvironment") == "production" ? "production" : "sandbox" }

    /// Shown only when this build names them, so no link leads to a page that doesn't exist.
    static var privacyPage: URL? { page("GluonsPrivacyURL") }
    static var helpPage: URL? { page("GluonsHelpURL") }
    private static func page(_ key: String) -> URL? { info(key).flatMap(URL.init(string:)).flatMap { $0.scheme == "https" && $0.host() != nil ? $0 : nil } }

    static var userAgent: String {
        let system = ProcessInfo.processInfo.operatingSystemVersion
        let number = "\(system.majorVersion).\(system.minorVersion)"
        #if os(macOS)
        return "Gluons/\(version) Mac OS X; macOS \(number)"
        #elseif targetEnvironment(macCatalyst)
        return "Gluons/\(version) Mac OS X; Catalyst \(number)"
        #else
        return "Gluons/\(version) \(UIDevice.current.userInterfaceIdiom == .pad ? "iPad" : "iPhone"); iOS \(number)"
        #endif
    }

    static func configuration() throws -> ServerConfiguration {
        #if DEBUG
        // Tests point a debug build at their own server on this computer. A release has no way to be pointed elsewhere.
        let environment = ProcessInfo.processInfo.environment
        if let api = environment["GLUONS_TEST_API"], !api.isEmpty {
            return try ServerConfiguration(api: api, web: environment["GLUONS_TEST_WEB"] ?? "http://localhost:3000", allowsLocalServer: true)
        }
        return try ServerConfiguration(api: info("GluonsAPIURL"), web: info("GluonsWebURL"), allowsLocalServer: true)
        #else
        return try ServerConfiguration(api: info("GluonsAPIURL"), web: info("GluonsWebURL"), allowsLocalServer: false)
        #endif
    }

    static func credentialStore(for configuration: ServerConfiguration) -> any CredentialStore {
        #if DEBUG
        if ProcessInfo.processInfo.environment["GLUONS_TEST_API"]?.isEmpty == false { return MemoryCredentialStore() }
        #endif
        return KeychainCredentialStore(service: Bundle.main.bundleIdentifier ?? "Gluons", server: configuration.apiURL)
    }
}
