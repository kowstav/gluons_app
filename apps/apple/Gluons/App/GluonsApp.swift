import GluonsKit
import SwiftUI

@main
struct GluonsApp: App {
    #if os(macOS)
    @NSApplicationDelegateAdaptor(SystemDelegate.self) private var system
    @AppStorage(Preference.menuBar) private var showsMenuBar = true
    #else
    @UIApplicationDelegateAdaptor(SystemDelegate.self) private var system
    #endif

    var body: some Scene {
        #if os(macOS)
        Window("Gluons", id: "main") {
            RootView().frame(minWidth: 720, minHeight: 520)
        }
        .defaultSize(width: 1080, height: 760)
        .commands { AppCommands() }

        Settings { SettingsView() }

        MenuBarExtra(isInserted: $showsMenuBar) { MenuBarView() } label: { MenuBarLabel() }
            .menuBarExtraStyle(.menu)
        #else
        WindowGroup { RootView() }
            .commands { AppCommands() }
        #endif
    }
}

enum Preference {
    static let menuBar = "showsMenuBar"
    static let lock = "appLock"
    static let more = "showsMore"
    static let askedForAlerts = "askedForAlerts"
}

/// The one running app. It exists before any window does, because an alert or Siri can start the app without one.
@MainActor
final class Gluons {
    static let shared = Gluons()

    /// Nil only when this build was made without a usable server address, which the first screen then explains.
    let model: AppModel?
    let problem: String?
    let router = Router()
    let inbox = Inbox()
    let lock = AppLock()
    let alerts = Alerts()

    private init() {
        do {
            let configuration = try Build.configuration()
            let model = AppModel(client: APIClient(configuration: configuration, store: Build.credentialStore(for: configuration), userAgent: Build.userAgent))
            self.model = model
            problem = nil
            alerts.model = model
            model.beforeSignOut = { [alerts, inbox, lock, router] in
                await alerts.forgetThisDevice()
                inbox.clear()
                router.reset()
                lock.reset()
            }
        } catch {
            model = nil
            problem = error.localizedDescription
        }
    }
}
