import GluonsKit
import SwiftUI

struct YouView: View {
    @Environment(AppModel.self) private var model
    @Environment(Inbox.self) private var inbox
    @Environment(AppLock.self) private var lock
    let organization: Organization
    #if os(iOS)
    @Environment(\.horizontalSizeClass) private var width
    #endif

    private var isCompact: Bool {
        #if os(iOS)
        width == .compact
        #else
        false
        #endif
    }

    var body: some View {
        Form {
            Section {
                VStack(alignment: .leading, spacing: 2) {
                    Text(model.session?.user.displayName ?? "").font(.title3.weight(.semibold))
                    Text(model.session?.user.email ?? "").font(.callout).foregroundStyle(Color.ink2).textSelection(.enabled)
                }
                LabeledContent("Role", value: Words.sentence(Words.human(organization.role)))
            }
            Section("Business") {
                LabeledContent("Open now") { BusinessMenu(organization: organization) }
                // An iPad or Mac has these in the sidebar.
                if isCompact {
                    PageRow(route: .problems, count: inbox.problems) { Label("Problems", systemImage: Place.problems.symbol) }
                    PageRow(route: .automations) { Label("Automations", systemImage: Place.automations.symbol) }
                    PageRow(route: .connections) { Label("Connections", systemImage: Place.connections.symbol) }
                }
                WebLink("Team and email addresses", path: "/security")
                WebLink("Everything else in Gluons Web", path: "/")
            }
            Section("You and this device") {
                PageRow(route: .security) { Label("Account security", systemImage: "lock.shield") }
                PageRow(route: .alerts) { Label("Alerts", systemImage: "bell.badge") }
                LockToggle()
                PageRow(route: .data) { Label("Your data and closing", systemImage: "externaldrive") }
            }
            Section {
                if let privacy = Build.privacyPage { Link(destination: privacy) { Label("Privacy", systemImage: "hand.raised") } }
                if let help = Build.helpPage { Link(destination: help) { Label("Help", systemImage: "questionmark.circle") } }
                LabeledContent("Version", value: Build.version)
                Button("Sign out", role: .destructive) { Task { await model.signOut() } }.foregroundStyle(Color.danger).accessibilityIdentifier("sign-out")
            }
        }
        .formStyle(.grouped).buttonStyle(.borderless).pageTitle("You")
    }
}

/// A row that opens a page through the router, so it works the same in tabs and beside a sidebar.
private struct PageRow<Title: View>: View {
    @Environment(Router.self) private var router
    let route: Route
    var count = 0
    @ViewBuilder let title: Title

    var body: some View {
        Button { router.push(route) } label: {
            HStack {
                title
                Spacer()
                if count > 0 { Text(count, format: .number).foregroundStyle(Color.ink2).monospacedDigit() }
                Image(systemName: "chevron.forward").font(.caption.weight(.semibold)).foregroundStyle(Color.ink2).accessibilityHidden(true)
            }
            .contentShape(.rect)
        }
        .buttonStyle(.plain)
    }
}

struct LockToggle: View {
    @Environment(AppLock.self) private var lock

    var body: some View {
        if let method = AppLock.method {
            VStack(alignment: .leading, spacing: 4) {
                Toggle(isOn: Binding(get: { lock.isOn }, set: { on in Task { await lock.turn(on: on) } })) { Label("Ask for \(method)", systemImage: method == "Face ID" ? "faceid" : method == "Touch ID" ? "touchid" : "lock") }
                Text("Asked each time you come back to Gluons.").font(.caption).foregroundStyle(Color.ink2)
                if let problem = lock.problem { Text(problem).font(.caption).foregroundStyle(Color.danger) }
            }
        } else { Label("Set a passcode on this device to lock Gluons.", systemImage: "lock.slash").font(.callout).foregroundStyle(Color.ink2) }
    }
}

struct AlertSettingsView: View {
    @Environment(Alerts.self) private var alerts
    @Environment(\.openURL) private var openURL

    var body: some View {
        Form {
            Section {
                switch alerts.status {
                case .checking: HStack { ProgressView().controlSize(.small); Text("Checking…") }
                case .on: Label("On for this device", systemImage: "bell.fill").foregroundStyle(Color.action)
                case .off: Button("Turn on alerts") { Task { await alerts.turnOn() } }
                case .blocked:
                    Label("Off in this device's settings", systemImage: "bell.slash")
                    Button("Open settings") { if let url = Self.systemSettings { openURL(url) } }
                case .unavailable(let why): Label(why, systemImage: "bell.slash").foregroundStyle(Color.ink2)
                }
            } footer: {
                Text("Gluons alerts you when something needs you. An alert shows your business's name and the update's title, also on a locked screen if this device allows that. Emails keep coming either way.")
            }
        }
        .formStyle(.grouped).pageTitle("Alerts").task { await alerts.refresh() }
    }

    private static var systemSettings: URL? {
        #if os(macOS)
        URL(string: "x-apple.systempreferences:com.apple.Notifications-Settings.extension?id=\(Bundle.main.bundleIdentifier ?? "")")
        #else
        URL(string: UIApplication.openNotificationSettingsURLString)
        #endif
    }
}
