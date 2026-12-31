import GluonsKit
import Observation
#if os(macOS)
import AppKit
#endif
import UserNotifications

/// How much waits for this person. It feeds the tab badges, the app icon and the Mac menu bar.
@MainActor @Observable
final class Inbox {
    private(set) var waiting: [Approval] = []
    private(set) var alerts = 0
    private(set) var problems = 0
    private(set) var hasRead = false
    /// Alerts about something other than a request in `waiting`.
    private var otherAlerts = 0
    var needsYou: Int { waiting.count + otherAlerts }

    func clear() {
        waiting = []
        alerts = 0
        otherAlerts = 0
        problems = 0
        hasRead = false
        showBadge()
    }

    /// A part this role can't see counts as nothing. Any other failure keeps the last count instead of showing zero.
    func read(_ business: BusinessAPI, for organization: Organization) async throws {
        async let approvals = organization.can(.readApprovals) ? business.approvals(.pending) : []
        async let feed = business.feed()
        async let incidents = organization.can(.readTasks) ? business.incidents("open") : []
        async let unsettled = organization.can(.readTasks) ? business.unsettled() : []
        let (newWaiting, notices, open, writes) = try await (approvals, feed.notifications, incidents, unsettled)
        try Task.checkCancellation()
        waiting = newWaiting
        alerts = notices.count(where: \.needsYou)
        let requests = Set(newWaiting.map(\.id))
        otherAlerts = notices.count { $0.needsYou && !$0.isAbout(requests) }
        problems = open.count(where: { $0.kind != "reconciliation_required" }) + writes.count
        hasRead = true
        showBadge()
    }

    private func showBadge() {
        #if os(macOS)
        NSApplication.shared.dockTile.badgeLabel = needsYou > 0 ? "\(needsYou)" : nil
        #else
        UNUserNotificationCenter.current().setBadgeCount(needsYou)
        #endif
    }
}
