import AppIntents
import GluonsKit

/// Siri, Spotlight and Shortcuts can say how much waits and open the app. Deciding stays in the app, beside the exact record.
struct WhatNeedsMe: AppIntent {
    static let title: LocalizedStringResource = "What Needs Me"
    static let description = IntentDescription("Says how many decisions and alerts wait for you in your open business.")
    static let authenticationPolicy = IntentAuthenticationPolicy.requiresAuthentication

    @MainActor func perform() async throws -> some IntentResult & ReturnsValue<Int> & ProvidesDialog {
        let app = Gluons.shared
        guard let model = app.model else { return .result(value: 0, dialog: "This copy of Gluons has no server address.") }
        if model.organization == nil { await model.refresh() }
        guard let organization = model.organization, let business = model.business else { return .result(value: 0, dialog: "Open Gluons and sign in first.") }
        try await app.inbox.read(business, for: organization)
        let approvals = app.inbox.waiting.count, alerts = app.inbox.alerts
        if approvals + alerts == 0 { return .result(value: 0, dialog: "Nothing is waiting on you in \(organization.name).") }
        let parts = [approvals > 0 ? "\(approvals) \(approvals == 1 ? "approval" : "approvals")" : nil, alerts > 0 ? "\(alerts) \(alerts == 1 ? "alert" : "alerts")" : nil].compactMap { $0 }
        return .result(value: approvals + alerts, dialog: "\(parts.formatted()) waiting on you in \(organization.name).")
    }
}

struct OpenApprovals: AppIntent {
    static let title: LocalizedStringResource = "Open Approvals"
    static let description = IntentDescription("Opens the requests waiting for your decision.")
    static let openAppWhenRun = true

    @MainActor func perform() async throws -> some IntentResult {
        Gluons.shared.model?.open(.approvals(id: nil))
        return .result()
    }
}

struct GluonsShortcuts: AppShortcutsProvider {
    static var appShortcuts: [AppShortcut] {
        AppShortcut(intent: WhatNeedsMe(), phrases: ["What needs me in \(.applicationName)", "Check \(.applicationName)"], shortTitle: "What needs me", systemImageName: "hand.point.up.left")
        AppShortcut(intent: OpenApprovals(), phrases: ["Open approvals in \(.applicationName)"], shortTitle: "Approvals", systemImageName: "checkmark.seal")
    }
}
