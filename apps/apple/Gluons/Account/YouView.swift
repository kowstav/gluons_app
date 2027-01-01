import GluonsKit
import SwiftUI

/// Who someone is and what is connected. Everything technical waits behind one row, and most of it can be asked for in a chat instead.
struct YouView: View {
    @Environment(AppModel.self) private var model
    @Environment(Inbox.self) private var inbox
    let organization: Organization
    @State private var loader = Loader<[Connection]>()
    @State private var showsAdvanced = false

    var body: some View {
        Form {
            Section {
                HStack(spacing: 14) {
                    Text(initials).font(.title3.weight(.bold)).dynamicTypeSize(...DynamicTypeSize.large).foregroundStyle(.white).frame(width: 54, height: 54).background(Color.brand, in: .circle).accessibilityHidden(true)
                    VStack(alignment: .leading, spacing: 2) {
                        Text(name).font(.title3.weight(.semibold))
                        Text(verbatim: [organization.name, organization.country].compactMap { $0 }.joined(separator: " · ")).font(.callout).foregroundStyle(Color.ink2)
                    }
                }
                .accessibilityElement(children: .combine)
                // A menu here leaves a large empty gap under itself in an iPhone's form, so this opens the page that lists them.
                if (model.session?.organizations.count ?? 0) > 1 {
                    Button { model.changeBusiness() } label: {
                        HStack {
                            Text("Change business")
                            Spacer()
                            Image(systemName: "chevron.forward").font(.caption.weight(.semibold)).foregroundStyle(Color.ink2).accessibilityHidden(true)
                        }
                        .contentShape(.rect)
                    }
                    .buttonStyle(.plain).accessibilityIdentifier("change-business")
                }
            }
            Section {
                ForEach(loader.value?.filter(\.isConnected) ?? []) { ConnectedRow(connection: $0) }
                if let error = loader.error, loader.value == nil { Text(error.localizedDescription).font(.callout).foregroundStyle(Color.ink2) }
                PageRow(route: .connections) { TitledRow(symbol: "plus", title: "Add or check a service", text: "One sign-in per service") }
            } header: { Text("Connections").foregroundStyle(Color.ink2) }
            Section {
                WebRow(path: "/add-to-chat") { TitledRow(symbol: "bubble.left.and.text.bubble.right", title: "ChatGPT, Claude and Gemini", text: "Type @gluons to start") }
            } header: { Text("Assistants").foregroundStyle(Color.ink2) }
            Section {
                PageRow(route: .alerts) { Label("Alerts", systemImage: "bell.badge") }
                LockToggle()
            } header: { Text("This device").foregroundStyle(Color.ink2) }
            Section {
                FoldButton(isOpen: $showsAdvanced) { Label("Advanced settings", systemImage: "slider.horizontal.3") }.accessibilityIdentifier("advanced")
                if showsAdvanced {
                    PageRow(route: .approvals, count: inbox.waiting.count) { Label("Approvals", systemImage: Place.approvals.symbol) }
                    PageRow(route: .problems, count: inbox.problems) { Label("Problems", systemImage: Place.problems.symbol) }
                    PageRow(route: .automations) { Label("Automations", systemImage: Place.automations.symbol) }
                    PageRow(route: .security) { Label("Account security", systemImage: "lock.shield") }
                    PageRow(route: .data) { Label("Your data and closing", systemImage: "externaldrive") }
                    WebLink("Team and email addresses", path: "/security")
                    WebLink("Everything else in Gluons Web", path: "/")
                }
            } footer: { Text("You can also ask your assistant to change most of these.").foregroundStyle(Color.ink2) }
            Section {
                LabeledContent("Signed in as") { Text(verbatim: model.session?.user.email ?? "").foregroundStyle(Color.ink2).copyableByPointer() }
                LabeledContent("Role") { Text(Words.sentence(Words.human(organization.role))).foregroundStyle(Color.ink2) }
                if let privacy = Build.privacyPage { Link(destination: privacy) { Label("Privacy", systemImage: "hand.raised") } }
                if let help = Build.helpPage { Link(destination: help) { Label("Help", systemImage: "questionmark.circle") } }
                LabeledContent("Version") { Text(verbatim: Build.version).foregroundStyle(Color.ink2) }
                Button("Sign out", role: .destructive) { Task { await model.signOut() } }.foregroundStyle(Color.danger).accessibilityIdentifier("sign-out")
            }
        }
        .formPage().buttonStyle(.borderless).pageTitle("You")
        .reads(loader) { organization.can(.readConnections) ? try await $0.connections() : [] }
    }

    private var name: String { model.session.map { $0.user.displayName.isEmpty ? $0.user.email : $0.user.displayName } ?? "" }
    private var initials: String { name.split(separator: " ").prefix(2).compactMap(\.first).map { $0.uppercased() }.joined() }
}

private struct TitledRow: View {
    let symbol: String
    let title: String
    let text: String

    var body: some View {
        HStack(spacing: 12) {
            Tile(symbol: symbol)
            VStack(alignment: .leading, spacing: 1) { Text(title).foregroundStyle(Color.ink); Text(text).font(.callout).foregroundStyle(Color.ink2) }
        }
    }
}

private struct ConnectedRow: View {
    let connection: Connection

    var body: some View {
        HStack {
            TitledRow(symbol: Self.symbol(connection.provider), title: Words.system(connection.provider), text: connection.environment == "simulator" ? "Simulator" : connection.accountDisplay ?? "Your account")
            Spacer()
            Label("Connected", systemImage: "checkmark.circle.fill").labelStyle(.iconOnly).foregroundStyle(Color.action)
        }
        .accessibilityElement(children: .combine)
    }

    private static func symbol(_ provider: String) -> String {
        switch provider {
        case "printful", "printify": "printer"
        case "shopify", "etsy", "tiktok_shop": "storefront"
        case "stripe", "razorpay", "paddle": "creditcard"
        case "shippo", "shiprocket": "shippingbox"
        case "loop_returns": "arrow.uturn.backward"
        case "klaviyo", "beehiiv", "ghost", "gmail": "envelope"
        case "erpnext": "tray.full"
        case "calcom": "calendar"
        default: "link"
        }
    }
}

/// A row that opens Gluons Web in the browser, where the person signs in themself.
private struct WebRow<Title: View>: View {
    @Environment(AppModel.self) private var model
    @Environment(\.openURL) private var openURL
    let path: String
    @ViewBuilder let title: Title

    var body: some View {
        Button { openURL(model.configuration.webPage(path)) } label: {
            HStack { title; Spacer(); Image(systemName: "arrow.up.right").font(.caption.weight(.semibold)).foregroundStyle(Color.ink2).accessibilityHidden(true) }.contentShape(.rect)
        }
        .buttonStyle(.plain).accessibilityHint("Opens Gluons in your browser")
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
                Text("Gluons alerts you when something needs you. An alert shows your business's name and the update's title, also on a locked screen if this device allows that. Emails keep coming either way.").foregroundStyle(Color.ink2)
            }
        }
        .formPage().pageTitle("Alerts").task { await alerts.refresh() }
    }

    private static var systemSettings: URL? {
        #if os(macOS)
        URL(string: "x-apple.systempreferences:com.apple.Notifications-Settings.extension?id=\(Bundle.main.bundleIdentifier ?? "")")
        #else
        URL(string: UIApplication.openNotificationSettingsURLString)
        #endif
    }
}
