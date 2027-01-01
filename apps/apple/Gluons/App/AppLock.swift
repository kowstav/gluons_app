import Foundation
import LocalAuthentication
import Observation

/// An optional lock with Face ID, Touch ID or the device passcode. It hides the app; signing in is separate.
@MainActor @Observable
final class AppLock {
    private(set) var isOn = UserDefaults.standard.bool(forKey: Preference.lock)
    private(set) var isLocked: Bool
    private(set) var problem: String?
    private var isAsking = false

    init() { isLocked = UserDefaults.standard.bool(forKey: Preference.lock) }

    /// What this device calls its unlock, or nil when it has none and a lock would shut the owner out.
    static var method: String? {
        let context = LAContext()
        guard context.canEvaluatePolicy(.deviceOwnerAuthentication, error: nil) else { return nil }
        switch context.biometryType {
        case .faceID: return "Face ID"
        case .touchID: return "Touch ID"
        case .opticID: return "Optic ID"
        default:
            #if os(macOS)
            return "your Mac password"
            #else
            return "your passcode"
            #endif
        }
    }

    func lock() { if isOn { isLocked = true } }

    func unlock() async {
        guard isLocked, !isAsking else { return }
        // The passcode was removed from this device since. Keeping the lock would only shut its owner out.
        guard Self.method != nil else { return isLocked = false }
        if await ask("Open Gluons") { isLocked = false }
    }

    /// Asked for both ways, so someone holding an unlocked phone can't turn it off, or lock its owner out.
    func turn(on: Bool) async {
        guard on != isOn, Self.method != nil, await ask(on ? "Turn on the Gluons lock" : "Turn off the Gluons lock") else { return }
        isOn = on
        UserDefaults.standard.set(on, forKey: Preference.lock)
    }

    /// After signing out there is nothing left to hide, and the next person must not meet the last one's lock.
    func reset() {
        isOn = false
        isLocked = false
        problem = nil
        UserDefaults.standard.removeObject(forKey: Preference.lock)
    }

    private func ask(_ reason: String) async -> Bool {
        isAsking = true
        defer { isAsking = false }
        problem = nil
        do { return try await LAContext().evaluatePolicy(.deviceOwnerAuthentication, localizedReason: reason) }
        catch let error as LAError where [.userCancel, .appCancel, .systemCancel].contains(error.code) { return false }
        catch {
            problem = error.localizedDescription
            return false
        }
    }
}
