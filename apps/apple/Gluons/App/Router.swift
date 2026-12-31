import GluonsKit
import Observation

/// The parts of the app. Three are for every day. The others open from them, and wait under More beside a sidebar.
enum Place: String, CaseIterable, Identifiable {
    case live, feed, you, approvals, problems, automations, connections

    static let tabs: [Place] = [.live, .feed, .you]
    static let more: [Place] = [.approvals, .problems, .automations, .connections]
    var id: Self { self }

    var title: String {
        switch self {
        case .live: "Live"
        case .feed: "Feed"
        case .approvals: "Approvals"
        case .problems: "Problems"
        case .automations: "Automations"
        case .connections: "Connections"
        case .you: "You"
        }
    }

    var symbol: String {
        switch self {
        case .live: "waveform.path.ecg"
        case .feed: "list.bullet.below.rectangle"
        case .approvals: "checkmark.seal"
        case .problems: "exclamationmark.triangle"
        case .automations: "gearshape.2"
        case .connections: "link"
        case .you: "person.crop.circle"
        }
    }

    /// Where a phone shows a place that has no tab: the tab that holds it, and the page that stands in for it.
    var onPhone: (tab: Place, page: Route)? {
        switch self {
        case .approvals: (.live, .approvals)
        case .problems: (.live, .problems)
        case .automations: (.you, .automations)
        case .connections: (.you, .connections)
        default: nil
        }
    }
}

enum Route: Hashable {
    case approvals, approval(String), problems, automations, automation(String), run(String), connections, store(String)
    case security, alerts, data
}

@MainActor @Observable
final class Router {
    var place = Place.live
    var paths: [Place: [Route]] = [:]
    /// A problem a link named, so the list can bring it into view.
    var problem: String?
    private(set) var isCompact = false
    /// What a link opened, until it has stayed on screen. A phone's stack can drop a page that opens while its tab is hidden.
    private var opening: (place: Place, pages: [Route], tries: Int)?

    func reset() {
        place = .live
        paths = [:]
        problem = nil
        opening = nil
    }

    /// Someone chose a tab, which outranks a link still on its way.
    func select(_ place: Place) {
        opening = nil
        self.place = place
    }

    func push(_ route: Route) {
        opening = nil
        paths[place, default: []].append(route)
    }

    func back() { _ = paths[place]?.popLast() }

    func show(_ place: Place, then route: Route? = nil) {
        var target = place, pages = route.map { [$0] } ?? []
        if isCompact, let own = place.onPhone {
            target = own.tab
            pages.insert(own.page, at: 0)
        }
        self.place = target
        paths[target] = pages
        opening = isCompact && !pages.isEmpty ? (target, pages, 0) : nil
    }

    /// The stack changed its own pages: someone went back, or it dropped a page a link was opening.
    func stackChanged(_ place: Place, to pages: [Route]) {
        paths[place] = pages
        guard let lost = opening, lost.place == place, pages != lost.pages, lost.tries < 5 else { return }
        opening?.tries += 1
        Task {
            try? await Task.sleep(for: .milliseconds(60))
            guard let opening, opening.place == lost.place, opening.pages == lost.pages, paths[place] != lost.pages else { return }
            paths[place] = lost.pages
        }
    }

    /// A dropped page goes about 20 milliseconds after it appears. Nobody can go back within this wait, so going back always works.
    func appeared(_ route: Route) {
        guard let opened = opening, opened.pages.last == route else { return }
        Task {
            try? await Task.sleep(for: .milliseconds(400))
            if let opening, opening.place == opened.place, opening.pages == opened.pages, paths[opened.place] == opened.pages { self.opening = nil }
        }
    }

    /// Returns a page the app can't show, for the browser.
    func go(to destination: Destination) -> String? {
        switch destination {
        case .live: show(.live)
        case .feed: show(.feed)
        case .you: show(.you)
        case .connections: show(.connections)
        case .approvals(let id): show(.approvals, then: id.map(Route.approval))
        case .problems(let id):
            problem = id
            show(.problems)
        case .automations: show(.automations)
        case .automation(let id): show(.automations, then: .automation(id))
        case .run(let id): show(.automations, then: .run(id))
        case .store(let plan): show(.live, then: .store(plan))
        case .web(let path): return path
        }
        return nil
    }

    /// An iPad window can become phone-sized at any time. What was open stays open in the other arrangement.
    func fit(compact: Bool) {
        guard compact != isCompact else { return }
        isCompact = compact
        opening = nil
        let pages = paths[place, default: []]
        if compact, let own = place.onPhone {
            place = own.tab
            paths[own.tab] = [own.page] + pages
        } else if !compact, let owner = Place.more.first(where: { $0.onPhone?.tab == place && $0.onPhone?.page == pages.first }) {
            paths[place] = []
            place = owner
            paths[owner] = Array(pages.dropFirst())
        }
    }
}
