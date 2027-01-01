import GluonsKit
import SwiftUI

/// Menus on the Mac, and the same shortcuts for a keyboard on an iPad.
struct AppCommands: Commands {
    private let app = Gluons.shared

    var body: some Commands {
        CommandMenu("Go") {
            ForEach(Array(Place.allCases.enumerated()), id: \.element) { at, place in
                Button(place.title) { app.router.show(place) }.keyboardShortcut(KeyEquivalent(Character("\(at + 1)")), modifiers: .command)
            }
            .disabled(app.model?.organization == nil || app.lock.isLocked)
        }
        CommandGroup(after: .toolbar) {
            Button("Reload") { Task { await app.model?.refresh() } }.keyboardShortcut("r").disabled(app.model?.session == nil)
        }
        CommandGroup(replacing: .help) {
            if let help = Build.helpPage { Link("Gluons Help", destination: help) }
        }
        #if os(macOS)
        CommandGroup(after: .appInfo) {
            Button("Lock Gluons") { app.lock.lock() }.keyboardShortcut("l", modifiers: [.command, .control]).disabled(!app.lock.isOn || app.lock.isLocked)
        }
        #endif
    }
}

#if os(macOS)
struct SettingsView: View {
    private let app = Gluons.shared
    @AppStorage(Preference.menuBar) private var showsMenuBar = true

    var body: some View {
        if let model = app.model {
            TabView {
                Form {
                    Toggle("Show Gluons in the menu bar", isOn: $showsMenuBar)
                    if model.session != nil { LockToggle() }
                }
                .formStyle(.grouped).tabItem { Label("General", systemImage: "gearshape") }
                Group { if model.session != nil { AlertSettingsView() } else { ContentUnavailableView("Sign in first", systemImage: "bell") } }.tabItem { Label("Alerts", systemImage: "bell.badge") }
            }
            .environment(model).environment(app.lock).environment(app.alerts).frame(width: 460, height: 280)
        }
    }
}

struct MenuBarLabel: View {
    private let inbox = Gluons.shared.inbox

    var body: some View {
        Image(systemName: inbox.needsYou > 0 ? "point.3.filled.connected.trianglepath.dotted" : "point.3.connected.trianglepath.dotted")
        if inbox.needsYou > 0 { Text(inbox.needsYou.formatted()) }
    }
}

struct MenuBarView: View {
    @Environment(\.openWindow) private var openWindow
    private let app = Gluons.shared

    var body: some View {
        if let model = app.model, let organization = model.organization, !app.lock.isLocked {
            Text(organization.isStopped ? "\(organization.name) · emergency stop is on" : organization.name)
            if !app.inbox.hasRead { Text("Checking…") } else if app.inbox.needsYou == 0 { Text("Nothing waiting on you") }
            ForEach(app.inbox.waiting.prefix(5)) { approval in Button("Review: \(approval.title)") { show { app.router.show(.approvals, then: .approval(approval.id)) } } }
            if app.inbox.waiting.count > 5 { Button("\(app.inbox.waiting.count - 5) more approvals…") { show { app.router.show(.approvals) } } }
            if app.inbox.alerts > 0 { Button("\(app.inbox.alerts) \(app.inbox.alerts == 1 ? "alert needs" : "alerts need") you") { show { app.router.show(.feed) } } }
            if app.inbox.problems > 0 { Button("\(app.inbox.problems) \(app.inbox.problems == 1 ? "problem" : "problems") to look at") { show { app.router.show(.problems) } } }
        } else { Text(app.lock.isLocked ? "Gluons is locked" : "Not signed in") }
        Divider()
        Button("Open Gluons") { show {} }.keyboardShortcut("o")
        SettingsLink()
        Button("Quit Gluons") { NSApplication.shared.terminate(nil) }.keyboardShortcut("q")
    }

    private func show(_ change: () -> Void) {
        change()
        openWindow(id: "main")
        NSApplication.shared.activate()
    }
}
#endif
