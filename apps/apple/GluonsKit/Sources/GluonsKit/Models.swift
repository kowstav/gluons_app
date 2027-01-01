import Foundation

// Replies from the API. Only what a screen needs is named; the server may add more at any time.

public struct SessionInfo: Decodable, Equatable, Sendable {
    public struct User: Decodable, Equatable, Sendable { public let id, email, displayName: String }
    public let user: User
    public let activeOrganizationId: String?
    public let organizations: [OrganizationSummary]
    public let mfaPending: Bool
    public let secondFactor: Bool?
    public let ownerSecondFactorRequired: Bool?
    public let environment: String
}

public struct OrganizationSummary: Decodable, Equatable, Identifiable, Sendable {
    public let id, name, role: String
    public let industry, country: String?
}

public struct Organization: Decodable, Equatable, Identifiable, Sendable {
    public let id, name, role: String
    public let country, timezone: String?
    public let permissions: [String]
    public let emergencyStopAt: Date?

    public func can(_ permission: Permission) -> Bool { permissions.contains(permission.rawValue) }
    public var isStopped: Bool { emergencyStopAt != nil }
    public var timeZone: TimeZone { timezone.flatMap(TimeZone.init(identifier:)) ?? .current }
}

public enum Permission: String, Sendable, CaseIterable {
    case readTasks = "tasks:read", controlTasks = "tasks:control"
    case readAutomations = "automations:read"
    case readApprovals = "approvals:read", decideApprovals = "approvals:decide"
    case acknowledgeAlerts = "alerts:acknowledge"
    case emergencyStop = "emergency:stop"
    case readLaunches = "launch:read", writeLaunches = "launch:write"
    case readReports = "reports:read"
    case readConnections = "connections:read", manageConnections = "connections:manage"
    case exportData = "data:export"
}

public struct Notice: Decodable, Equatable, Identifiable, Sendable {
    /// An answer someone can give in the feed. It changes a draft at most; anything a provider would see still asks for approval.
    public struct Choice: Decodable, Equatable, Identifiable, Sendable { public let id, label: String }
    public let id, kind, severity, title, body: String
    public let link, recipientRole, email: String?
    public var read: Bool
    public var acknowledged: Bool
    public let escalated: Bool
    public let createdAt: Date
    public let sample: Bool?
    /// Products the post is about. Only pictures shipped with the app are shown.
    public let designs: [String]?
    public let choices: [Choice]?
    /// What the chosen answer did, in words.
    public var outcome: String?

    /// The tag beside the time already says it is demo data, so the sentence doesn't have to.
    public var text: String { sample == true && body.hasSuffix(" (Demo data)") ? String(body.dropLast(12)) : body }
    public var needsYou: Bool { severity == "action" && !acknowledged }

    /// The feed also announces each request, so a request and the post about it are one thing that waits, not two.
    public func isAbout(_ approvals: Set<String>) -> Bool {
        guard let link, case .approvals(let id?) = Destination(path: link) else { return false }
        return approvals.contains(id)
    }
}

public struct FeedPage: Decodable, Equatable, Sendable {
    public let notifications: [Notice]
    public let nextCursor: String?

    public init(notifications: [Notice], nextCursor: String?) {
        self.notifications = notifications
        self.nextCursor = nextCursor
    }
}

public struct WeekReport: Decodable, Equatable, Sendable {
    public struct Denominators: Decodable, Equatable, Sendable { public let runs: Int }
    public let pendingApprovals: Int
    public let denominators: Denominators
    public let sales: Sales?
}

/// What the business sold in the period. Totals come from the server; the app never adds up money itself.
public struct Sales: Decodable, Equatable, Sendable {
    public struct Day: Equatable, Identifiable, Sendable {
        public let id: String
        public let date: Date
        public let amount: Decimal
    }
    public let currency, total: String
    public let orders: Int
    public let dailyUtc: [String: String]
    public let sample: Bool

    /// Oldest first. Days are UTC, as the server counts them.
    public func days(_ count: Int = 7, until now: Date = Date()) -> [Day] {
        var calendar = Calendar(identifier: .gregorian)
        calendar.timeZone = .gmt
        return (0..<count).reversed().map { back in
            let date = now.addingTimeInterval(Double(-back) * 86_400), parts = calendar.dateComponents([.year, .month, .day], from: date)
            let key = String(format: "%04d-%02d-%02d", parts.year ?? 0, parts.month ?? 0, parts.day ?? 0)
            return Day(id: key, date: date, amount: dailyUtc[key].flatMap { Decimal(string: $0, locale: Locale(identifier: "en_US_POSIX")) } ?? 0)
        }
    }
}

/// The shop a launch plan describes, before anything is published.
public struct StorePreview: Decodable, Equatable, Identifiable, Sendable {
    public struct Product: Decodable, Equatable, Identifiable, Sendable {
        public let id, name, colour, price, marginPct, priceSource: String
        public var isYourPrice: Bool { priceSource == "owner" }
    }
    public struct Costs: Decodable, Equatable, Sendable { public let shirt, shipping: String }
    public let launchPlanId, name, currency, marginFloorPct, note: String
    public let estimatedCosts: Costs
    public let products: [Product]
    public var id: String { launchPlanId }
}

public struct Automation: Decodable, Equatable, Identifiable, Sendable {
    public struct PendingApproval: Decodable, Equatable, Identifiable, Sendable { public let id, title: String }
    public let id, name, skillId, status: String
    public let mode: String?
    public let version: Int
    public let createdAt: Date
    public let monthlyBudgetUsd: String?
    public let runCounts: [String: Int]?
    public let pendingApprovals: [PendingApproval]?

    public var isTrial: Bool { status.hasPrefix("trial_") }
    /// Shown on Live, the same set as Gluons Web.
    public var isUnderWay: Bool { isTrial || ["active", "waiting_external", "reconciliation_required", "cancel_requested"].contains(status) }
    /// Set up, and waiting for the owner before it does anything.
    public var hasNotStarted: Bool { ["draft", "configuring", "ready", "awaiting_activation"].contains(status) }
    public var hasEnded: Bool { ["cancelled", "completed", "failed_terminal"].contains(status) }
    public var canPause: Bool { !hasEnded && !["paused", "cancel_requested", "draft", "configuring", "ready"].contains(status) }
    public var canResume: Bool { status == "paused" }
}

public struct LaunchPlan: Decodable, Equatable, Identifiable, Sendable {
    public struct Archetype: Decodable, Equatable, Sendable { public let id: String }
    public struct State: Decodable, Equatable, Sendable { public let started: Bool?; public let archetype: Archetype? }
    public let id, goal, stage: String
    public let branchStatus: String?
    public let version: Int
    public let state: State

    public var isUnderWay: Bool { state.started == true && !["PAUSED", "CANCELLED"].contains(branchStatus ?? "") }
    /// The business types whose plan comes with a store preview, as in Gluons Web.
    public var showsAStore: Bool { branchStatus != "CANCELLED" && ["print_on_demand_merch", "clothing_streetwear_brand"].contains(state.archetype?.id) }
}

public struct Disclosure: Decodable, Equatable, Sendable { public let disclosure: String? }

public struct Run: Decodable, Equatable, Identifiable, Sendable {
    public struct Step: Decodable, Equatable, Sendable { public let nodeId, status: String }
    public let id, status: String
    public let automationId, mode, environment, source: String?
    public let costUsd: String?
    public let error: JSONValue?
    public let createdAt: Date
    public let startedAt, finishedAt: Date?
    public let steps: [Step]?
    public let events: [RunEvent]?
    public let receipts: [Receipt]?
}

public struct RunEvent: Decodable, Equatable, Identifiable, Sendable {
    public let seq: Int
    public let type: String
    public let data: JSONValue?
    public let at: Date
    public var id: Int { seq }
}

public struct Diagnosis: Decodable, Equatable, Sendable {
    public struct Explanation: Decodable, Equatable, Sendable {
        public let whatHappened, whatToDo: String
        public let link: String?
        public let continuesByItself: Bool?
    }
    public let explanation: Explanation?
}

public struct Receipt: Decodable, Equatable, Identifiable, Sendable {
    public let id, action, status: String
    public let environment, provider, providerObjectId, approvalId: String?
    public let verified: Bool
    public let verifiedAt: Date?
    public let readback: JSONValue?
    public let warnings: [JSONValue]?
    public let irreversible: Bool?
    public let amountMinor: Int64?
    public let attempts: Int?
    public let createdAt: Date

    public var amount: String? { amountMinor.map { Words.amount(minor: $0, currency: readback?["currency"]?.string ?? "USD") } }
}

public struct Evidence: Decodable, Equatable, Sendable {
    public let receipts: [Receipt]
    public let verifiedCount: Int
}

public struct Approval: Decodable, Equatable, Identifiable, Sendable {
    public struct Decision: Decodable, Equatable, Sendable {
        public let role, decision, reason, via: String?
        public let decidedAt: Date
    }
    public let id, action, status, title, summary: String
    public let kind, riskTier, externalSystem, environment, runId, automationId: String?
    public let recordsBefore, recordsAfterPreview, sourceEvidence: JSONValue?
    public let estimatedCostUsd: String?
    public let amountMinor: Int64?
    public let requiredApprovals: Int
    public let expiresAt, createdAt: Date
    public let decidedAt: Date?
    public let version: Int
    public let decisions: [Decision]?

    public var isPending: Bool { status == "pending" }
    public var currency: String { recordsAfterPreview?["currency"]?.string ?? "USD" }
    public var amount: String? { amountMinor.map { Words.amount(minor: $0, currency: currency) } }

    /// The exact record, for someone who wants to check the words against it.
    public var record: JSONValue {
        ["action": .string(action), "before": recordsBefore ?? .null, "after": recordsAfterPreview ?? .null, "source_evidence": sourceEvidence ?? .null,
         "risk_tier": riskTier.map(JSONValue.string) ?? .null, "approval_id": .string(id)]
    }
}

public enum ApprovalStatus: String, CaseIterable, Sendable { case pending, approved, denied, expired }

/// An order Gluons would not guess at, beside the customer's own words. Those words are untrusted: they are shown and never followed.
public struct OrderReview: Decodable, Equatable, Sendable {
    public struct Line: Decodable, Equatable, Sendable {
        public let raw, unit, itemText, sku, name: String?
        public let quantity: Double?
        public let problems, candidates: [String]?
    }
    public struct Item: Decodable, Equatable, Identifiable, Sendable {
        public let sku, name: String
        public let unit: String?
        public var id: String { sku }
    }
    public let message: String
    public let subject, customer, deliveryDate: String?
    public let duplicate: Bool
    public let lines: [Line]
    public let items: [Item]
}

public struct Incident: Decodable, Equatable, Identifiable, Sendable {
    public let id, kind, severity, summary, status: String
    public let runId, automationId: String?
    public let diagnosis: JSONValue?
    public let createdAt: Date

    private static let repeatable: Set = ["run.advance", "gmail.sync", "gmail.ingest", "whatsapp.process", "automation.finalize_cancel"]
    public var canRunAgain: Bool {
        kind == "dead_letter" && status == "open" && diagnosis?["retried_at"]?.string == nil && Self.repeatable.contains(diagnosis?["kind"]?.string ?? "")
    }
}

/// A write that never got a clear answer.
public struct UnsettledAction: Decodable, Equatable, Identifiable, Sendable {
    public let receiptId, title, status, environment, explanation: String
    public let provider, account, runId, automation: String?
    public let approved: JSONValue?
    public let differences: [JSONValue]
    public let since: Date
    public var id: String { receiptId }
}

public struct CheckResult: Decodable, Equatable, Sendable {
    public let result: String

    public var words: String {
        switch result {
        case "matches": "Found, and it matches what you approved. The work continues."
        case "differs": "Found, but it differs from what you approved. Correct it there, then check again."
        case "not_found": "No matching record was found. You can send it again in the next 15 minutes."
        case "account_needs_reconnecting": "The account needs reconnecting before Gluons can look. Open Connections first."
        default: "Gluons couldn't look it up right now. Nothing changed."
        }
    }
}

public struct Connection: Decodable, Equatable, Identifiable, Sendable {
    public let id, provider, status, environment: String
    public let accountDisplay, health: String?
    public let accountConfirmed: Bool
    public let lastCheckedAt: Date?

    public var isConnected: Bool { status == "connected" }
}

public struct SignedInDevice: Decodable, Equatable, Identifiable, Sendable {
    public let id: String
    public let ip, userAgent: String?
    public let createdAt: Date
    public let lastSeenAt: Date?

    public var name: String {
        let agent = userAgent ?? ""
        let device = ["iPhone", "iPad"].first(where: agent.contains) ?? (agent.contains("Mac OS X") || agent.contains("Macintosh") ? "Mac"
            : agent.contains("Android") ? "Android" : agent.contains("Windows") ? "Windows" : agent.contains("Linux") ? "Linux" : "Unknown device")
        if agent.hasPrefix("Gluons/") { return "Gluons app on \(device)" }
        let browser = agent.contains("Edg/") ? "Edge" : agent.contains("Firefox/") ? "Firefox" : agent.contains("Chrome/") ? "Chrome" : agent.contains("Safari/") ? "Safari" : nil
        return browser.map { "\($0) on \(device)" } ?? device
    }
}

public struct SessionList: Decodable, Equatable, Sendable {
    public let sessions: [SignedInDevice]
    public let current: String?
}

public struct FactorStatus: Decodable, Equatable, Sendable {
    public struct Recovery: Decodable, Equatable, Sendable {
        public let readyAt, expiresAt: Date
        public let ready: Bool
    }
    public let enabled: Bool
    public let enabledAt: Date?
    public let recoveryCodesLeft: Int?
    public let passkeyCanReset, hasPasskey, mailboxProved: Bool
    public let recovery: Recovery?
}

public struct PasskeyStatus: Decodable, Equatable, Sendable { public let available, enrolled, recoveryAvailable: Bool }
public struct AuthenticatorSetup: Decodable, Equatable, Sendable { public let secret, otpauthUri: String; public let ticket: String? }
public struct RecoveryCodes: Decodable, Equatable, Sendable { public let recoveryCodes: [String] }
public struct PasskeyChallenge: Decodable, Equatable, Sendable { public let challengeId: String; public let options: JSONValue }
public struct DeviceStatus: Decodable, Equatable, Sendable { public let available, registered: Bool }

public struct AccountStatus: Decodable, Equatable, Sendable {
    public struct Business: Decodable, Equatable, Sendable { public let name: String }
    public let businesses: Int
    public let onlyOwnerOf: [Business]
}

public struct ExportManifest: Decodable, Equatable, Sendable {
    public struct Dataset: Decodable, Equatable, Sendable { public let name: String }
    public let datasets: [Dataset]
    public let notIncluded, limitations: JSONValue?
}

public struct ExportPage: Decodable, Equatable, Sendable {
    public let records: [JSONValue]
    public let nextCursor: String?
}

public struct ClosingReport: Decodable, Equatable, Sendable {
    public struct Manual: Decodable, Equatable, Sendable { public let provider, action: String }
    public struct Retained: Decodable, Equatable, Sendable { public let table, reason: String }
    public let needsManualAction: [Manual]
    public let retained: [Retained]
    public let notDone: [String]
}

public struct DemoStatus: Decodable, Equatable, Sendable {
    public let enabled: Bool
    public let label, business: String?
    enum CodingKeys: String, CodingKey { case enabled, label, business }
}
