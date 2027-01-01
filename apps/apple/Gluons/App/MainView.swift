import GluonsKit
import SwiftUI

/// The open business in three pages: tabs on a phone, a sidebar on an iPad or Mac.
struct MainView: View {
    @Environment(AppModel.self) private var model
    @Environment(Router.self) private var router
    @Environment(Inbox.self) private var inbox
    @Environment(Alerts.self) private var alerts
    @Environment(\.scenePhase) private var scenePhase
    @Environment(\.openURL) private var openURL
    #if os(iOS)
    @Environment(\.horizontalSizeClass) private var width
    #endif
    let organization: Organization
    @State private var title = ""
    @AppStorage(Preference.more) private var showsMore = false
    /// Wider with larger text, so the name of a page is never cut.
    @ScaledMetric(relativeTo: .body) private var sidebarWidth: CGFloat = 220

    private struct ReadKey: Hashable { let revision: Int; let isVisible: Bool }

    private var isCompact: Bool {
        #if os(iOS)
        width == .compact
        #else
        false
        #endif
    }

    var body: some View {
        Group { if isCompact { tabs } else { sidebar } }
            .onChange(of: isCompact, initial: true) { router.fit(compact: isCompact) }
            .onChange(of: model.destination, initial: true) { follow() }
            .task(id: ReadKey(revision: model.revision, isVisible: scenePhase != .background)) {
                guard scenePhase != .background || Self.countsInBackground else { return }
                await alerts.refresh()
                repeat {
                    if let business = model.business {
                        do { try await inbox.read(business, for: organization) } catch { await model.noticed(error) }
                    }
                    try? await Task.sleep(for: .seconds(scenePhase == .active ? 30 : 120))
                } while !Task.isCancelled
            }
    }

    /// The Mac menu bar keeps its count while the window is behind others.
    private static var countsInBackground: Bool {
        #if os(macOS)
        true
        #else
        false
        #endif
    }

    private func follow() {
        guard let destination = model.takeDestination(), let path = router.go(to: destination) else { return }
        openURL(model.configuration.webPage(path))
    }

    private var tabs: some View {
        TabView(selection: Binding(get: { router.place }, set: { router.select($0) })) {
            ForEach(Place.tabs) { place in
                stack(place).tabItem { Label(place.title, systemImage: place.symbol) }.badge(count(place)).tag(place)
            }
        }
    }

    private var sidebar: some View {
        NavigationSplitView {
            List(selection: Binding(get: { Optional(router.place) }, set: { if let place = $0 { router.show(place) } })) {
                ForEach(Place.tabs) { row($0) }
                // Closed until someone wants it, or until a link leads to something inside.
                Section(isExpanded: Binding(get: { showsMore || Place.more.contains(router.place) }, set: { showsMore = $0 })) { ForEach(Place.more) { row($0) } } header: { Text("More").foregroundStyle(Color.ink2) }
            }
            .navigationTitle(organization.name)
            .navigationSplitViewColumnWidth(min: 200, ideal: min(sidebarWidth, 420), max: max(300, min(sidebarWidth, 420)))
            .safeAreaInset(edge: .bottom) { BusinessMenu(organization: organization).padding(12) }
        } detail: { detail }
    }

    /// The system draws a count in faint grey, and an iPad's chosen row in green on grey. Both are hard to read.
    #if os(iOS)
    private static let rowInk = AnyShapeStyle(Color.ink)
    #else
    private static let rowInk = AnyShapeStyle(.primary)
    #endif

    private func row(_ place: Place) -> some View {
        Label { Text(place.title).foregroundStyle(Self.rowInk) } icon: { Image(systemName: place.symbol) }
            .badge(count(place) > 0 ? Text(count(place), format: .number).foregroundStyle(Self.rowInk) : nil)
            .tag(place).accessibilityIdentifier("place-\(place.rawValue)")
    }

    private func count(_ place: Place) -> Int {
        switch place {
        case .feed: inbox.alerts
        case .approvals: inbox.waiting.count
        case .problems: inbox.problems
        default: 0
        }
    }

    /// Shows the router's pages directly. A navigation stack beside a sidebar drops a page that a link opens while the last
    /// section still has one open (macOS 26), and someone then decides about the wrong thing. Pages underneath keep their place.
    private var detail: some View {
        let place = router.place, pages = router.paths[place] ?? []
        return ZStack {
            screen(place).stopBanner(organization).layer(isTop: pages.isEmpty)
            ForEach(Array(pages.enumerated()), id: \.offset) { at, route in
                page(route).seen(at: route).id(route).stopBanner(organization).layer(isTop: at == pages.count - 1)
            }
        }
        // Asked for its smallest size, a page wraps its messages into a tall sliver, and the split view would then make the page
        // that tall and centre it, with its top behind the title bar. The page sets its own smallest size instead.
        .frame(minWidth: 380, maxWidth: .infinity, minHeight: 200, maxHeight: .infinity, alignment: .top)
        .id(place)
        .environment(\.isWide, true)
        .onPreferenceChange(PageTitle.self) { title = $0 ?? "" }
        .navigationTitle(title)
        .toolbar {
            if !pages.isEmpty {
                ToolbarItem(placement: .navigation) {
                    Button { router.back() } label: { Label("Back", systemImage: "chevron.backward") }.keyboardShortcut("[").help("Back").accessibilityIdentifier("back")
                }
            }
            if organization.can(.emergencyStop), !organization.isStopped { ToolbarItem(placement: .primaryAction) { StopEverythingButton(organization: organization) } }
        }
    }

    private func stack(_ place: Place) -> some View {
        NavigationStack(path: Binding(get: { router.paths[place] ?? [] }, set: { router.stackChanged(place, to: $0) })) {
            screen(place).stopBanner(organization)
                .navigationDestination(for: Route.self) { route in
                    // Its own identity for each record, so a note typed for one request can never reach another.
                    page(route).seen(at: route).id(route).stopBanner(organization).onAppear { router.appeared(route) }
                }
        }
    }

    @ViewBuilder private func page(_ route: Route) -> some View {
        switch route {
        case .approvals: ApprovalsView()
        case .store(let plan): StoreView(plan: plan)
        case .approval(let id): ApprovalView(id: id)
        case .problems: ProblemsView()
        case .automations: AutomationsView()
        case .automation(let id): AutomationView(id: id)
        case .run(let id): RunView(id: id)
        case .connections: ConnectionsView()
        case .security: SecurityView()
        case .alerts: AlertSettingsView()
        case .data: DataView()
        }
    }

    @ViewBuilder private func screen(_ place: Place) -> some View {
        switch place {
        case .live: LiveView(organization: organization)
        case .feed: FeedView(organization: organization)
        case .approvals: ApprovalsView()
        case .problems: ProblemsView()
        case .automations: AutomationsView()
        case .connections: ConnectionsView()
        case .you: YouView(organization: organization)
        }
    }
}

struct BusinessMenu: View {
    @Environment(AppModel.self) private var model
    let organization: Organization

    var body: some View {
        Menu {
            ForEach(model.session?.organizations ?? []) { business in
                Button { Task { do { try await model.open(business: business.id) } catch { await model.noticed(error) } } } label: {
                    if business.id == organization.id { Label(business.name, systemImage: "checkmark") } else { Text(business.name) }
                }
                .disabled(business.id == organization.id)
            }
            Divider()
            Button("All businesses…") { model.changeBusiness() }
            Button("Sign out") { Task { await model.signOut() } }
        } label: { Label { Text(organization.name).fixedSize(horizontal: false, vertical: true) } icon: { Image(systemName: "building.2") } }
        .accessibilityLabel("Business: \(organization.name)")
    }
}

/// The title of the page on top. Pages underneath give none.
nonisolated struct PageTitle: PreferenceKey {
    static let defaultValue: String? = nil
    static func reduce(value: inout String?, nextValue: () -> String?) { value = nextValue() ?? value }
}

extension EnvironmentValues {
    @Entry var isWide = false
    /// A page under another one stays as it was, and stops reading until it is on top again.
    @Entry var isCovered = false
}

private struct PageTitleModifier: ViewModifier {
    @Environment(\.isWide) private var isWide
    @Environment(\.isCovered) private var isCovered
    let title: String

    func body(content: Content) -> some View {
        if isWide { content.preference(key: PageTitle.self, value: isCovered ? nil : title) } else { content.navigationTitle(title) }
    }
}

extension View {
    func pageTitle(_ title: String) -> some View { modifier(PageTitleModifier(title: title)) }
}

private extension View {
    func layer(isTop: Bool) -> some View { opacity(isTop ? 1 : 0).allowsHitTesting(isTop).accessibilityHidden(!isTop).disabled(!isTop).environment(\.isCovered, !isTop) }

    func stopBanner(_ organization: Organization) -> some View {
        banner { if organization.isStopped { StopBanner(organization: organization) } }
    }
}

/// On every screen while the emergency stop is on, because it changes what every screen means.
struct StopBanner: View {
    @Environment(AppModel.self) private var model
    let organization: Organization
    @State private var change = Change()
    @State private var isAsking = false

    var body: some View {
        VStack(alignment: .leading, spacing: 6) {
            Flow(endsAtEdge: true) {
                Label("Emergency stop is on. New external actions are blocked for this business.", systemImage: "hand.raised.fill")
                    .font(.callout.weight(.medium)).fixedSize(horizontal: false, vertical: true)
                if organization.can(.emergencyStop) { Button("Release stop") { isAsking = true }.buttonStyle(.borderless).disabled(change.isBusy) }
            }
            Outcome(change: change)
        }
        .bannerStyle().seen(as: "stop-banner")
        .confirmationDialog("Let \(organization.name) act again?", isPresented: $isAsking, titleVisibility: .visible) {
            Button("Release stop") { Task { await change.run(model: model) {
                guard let business = model.business else { return }
                try await business.setEmergencyStop(false)
                await model.refresh()
            } } }
        } message: { Text("Running automations and approved work continue, within the limits you signed.") }
    }
}
