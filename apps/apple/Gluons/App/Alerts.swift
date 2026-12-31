import Foundation
import GluonsKit
import Observation
import UserNotifications
#if os(macOS)
import AppKit
#else
import UIKit
#endif

/// Alerts on this device. Apple delivers them; they carry a title and a page, and the app reads the rest from Gluons.
@MainActor @Observable
final class Alerts {
    enum Status: Equatable {
        case checking, off, on
        /// Turned off in the system's own settings, which only the person can change.
        case blocked
        case unavailable(String)
    }

    private(set) var status = Status.checking
    weak var model: AppModel?
    private var isRegistered = false

    /// Reads where things stand and, when alerts are allowed, gives the server this device's current address.
    func refresh() async {
        guard let model, model.session != nil, !model.isWaitingForCode else { return }
        guard Build.isSignedByTeam else { return status = .unavailable("This copy of Gluons was built without an Apple Developer team, so Apple won't deliver alerts to it.") }
        do {
            let device = try await model.account.device()
            guard device.available else { return status = .unavailable("This Gluons server doesn't send alerts to devices yet. Email still works.") }
            switch await UNUserNotificationCenter.current().notificationSettings().authorizationStatus {
            case .denied:
                status = .blocked
                if device.registered { try await model.account.unregisterDevice() }
            case .notDetermined: status = .off
            default:
                status = device.registered || isRegistered ? .on : .checking
                registerWithApple()
            }
        } catch {
            if status == .checking { status = .unavailable(error.localizedDescription) }
        }
    }

    func turnOn() async {
        UserDefaults.standard.set(true, forKey: Preference.askedForAlerts)
        do {
            guard try await UNUserNotificationCenter.current().requestAuthorization(options: [.alert, .sound, .badge]) else { return status = .blocked }
            status = .checking
            registerWithApple()
        } catch { status = .unavailable(error.localizedDescription) }
    }

    private func registerWithApple() {
        #if os(macOS)
        NSApplication.shared.registerForRemoteNotifications()
        #else
        UIApplication.shared.registerForRemoteNotifications()
        #endif
    }

    func received(token: Data) async {
        guard let model, model.session != nil else { return }
        #if os(macOS) || targetEnvironment(macCatalyst)
        let platform = "macos"
        #else
        let platform = "ios"
        #endif
        do {
            isRegistered = try await model.account.registerDevice(token: token.map { String(format: "%02x", $0) }.joined(), platform: platform,
                                                                  environment: Build.pushEnvironment, version: Build.version).registered
            status = isRegistered ? .on : .off
        } catch {
            await model.noticed(error)
            status = .unavailable(error.localizedDescription)
        }
    }

    func failed(_ error: any Error) { status = .unavailable("Apple couldn't set up alerts on this device: \(error.localizedDescription)") }

    /// Runs while the sign-in still counts, so a signed-out device stops ringing.
    func forgetThisDevice() async {
        _ = try? await model?.account.unregisterDevice()
        isRegistered = false
        status = .checking
        UNUserNotificationCenter.current().removeAllDeliveredNotifications()
    }

    func opened(_ message: PushMessage) async {
        guard let model else { return }
        await model.open(message)
        if let id = message.notificationId, model.organization?.id == message.organizationId { try? await model.business?.markRead(id) }
    }
}

extension AppModel {
    var isWaitingForCode: Bool { phase == .needsCode }
}

/// The callbacks Apple still sends to an app delegate.
final class SystemDelegate: NSObject, UNUserNotificationCenterDelegate {
    private func start() {
        UNUserNotificationCenter.current().delegate = self
        _ = Gluons.shared
    }

    nonisolated func userNotificationCenter(_ center: UNUserNotificationCenter, willPresent notification: UNNotification,
                                            withCompletionHandler done: @escaping (UNNotificationPresentationOptions) -> Void) {
        Task { @MainActor in Gluons.shared.model?.changed() }
        done([.banner, .list, .sound])
    }

    nonisolated func userNotificationCenter(_ center: UNUserNotificationCenter, didReceive response: UNNotificationResponse, withCompletionHandler done: @escaping () -> Void) {
        let message = response.actionIdentifier == UNNotificationDefaultActionIdentifier ? PushMessage(userInfo: response.notification.request.content.userInfo) : nil
        Task { @MainActor in if let message { await Gluons.shared.alerts.opened(message) } }
        done()
    }
}

#if os(macOS)
extension SystemDelegate: NSApplicationDelegate {
    func applicationWillFinishLaunching(_ notification: Notification) { start() }

    func applicationDidFinishLaunching(_ notification: Notification) {
        let center = NSWorkspace.shared.notificationCenter
        for name in [NSWorkspace.screensDidSleepNotification, NSWorkspace.sessionDidResignActiveNotification] {
            center.addObserver(forName: name, object: nil, queue: .main) { _ in MainActor.assumeIsolated { Gluons.shared.lock.lock() } }
        }
    }

    /// Closing the window leaves the menu bar item and alerts working.
    func applicationShouldTerminateAfterLastWindowClosed(_ sender: NSApplication) -> Bool { !UserDefaults.standard.bool(forKey: Preference.menuBar, default: true) }

    func application(_ application: NSApplication, didRegisterForRemoteNotificationsWithDeviceToken token: Data) { Task { await Gluons.shared.alerts.received(token: token) } }
    func application(_ application: NSApplication, didFailToRegisterForRemoteNotificationsWithError error: any Error) { Gluons.shared.alerts.failed(error) }
}
#else
extension SystemDelegate: UIApplicationDelegate {
    func application(_ application: UIApplication, willFinishLaunchingWithOptions options: [UIApplication.LaunchOptionsKey: Any]? = nil) -> Bool {
        start()
        return true
    }

    func application(_ application: UIApplication, didRegisterForRemoteNotificationsWithDeviceToken token: Data) { Task { await Gluons.shared.alerts.received(token: token) } }
    func application(_ application: UIApplication, didFailToRegisterForRemoteNotificationsWithError error: any Error) { Gluons.shared.alerts.failed(error) }
}
#endif

extension UserDefaults {
    func bool(forKey key: String, default fallback: Bool) -> Bool { object(forKey: key) == nil ? fallback : bool(forKey: key) }
}
