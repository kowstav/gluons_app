import Foundation

/// Turns stored names into words, amounts and dates. The wording matches Gluons Web (`readable.tsx`).
public enum Words {
    private static let labels = [
        "sku": "Item", "unit_price_minor": "Price each", "quantity": "Quantity", "items": "Items", "delivery_date": "Delivery date",
        "requires_approval_for": "Asks you before", "allowed_actions": "May do", "connection_ids": "Accounts it may use",
        "spend_limit_minor_per_month": "Monthly limit", "per_action_limit_minor": "Limit per action", "auto_limits": "May do without asking",
        "resource_filters": "Only for", "allowed_recipients": "Recipients", "data_disclosures": "Shares", "expires_at": "Expires",
        "max_amount_minor": "Up to", "would_escalate": "Asks a person", "simulated": "Test only",
        "source_hash": "Fingerprint of the original message", "provider_object_id": "Record number", "grand_total": "Total",
        "docstatus": "Document state",
    ]
    private static let actions = ["erp.order.create": "Create an order", "email.send": "Send an email", "email.reply": "Reply to an email"]
    private static let systems = [
        "erpnext": "ERPNext", "whatsapp_business": "WhatsApp Business", "elevenlabs": "ElevenLabs", "tiktok_shop": "TikTok Shop",
        "calcom": "Cal.com", "cjdropshipping": "CJ Dropshipping", "amazon_sp_api": "Amazon", "stripe_connect": "Stripe",
    ]
    private static let places = ["simulator": "Simulator", "sandbox": "Test account", "staging": "Test account", "production": "Live account"]
    private static let topics = [
        "order_received": "Sales", "cost_drift": "Margins", "shipping_exception": "Shipping", "social_drafts": "Marketing", "draft_ready": "Drafts",
        "plan_ready": "Plan", "connection_ready": "Connections", "return_requested": "Returns", "approval_requested": "Approvals",
    ]
    private static let lineProblems = [
        "ambiguous_sku": "More than one product fits.", "unknown_item": "No product fits.", "invalid_unit": "This product isn't sold in that unit.",
        "invalid_quantity": "The quantity isn't a whole number.", "unavailable": "There isn't enough in stock.",
        "repeated_item": "This product is already on another line.",
    ]

    public static func sentence(_ text: String) -> String { text.prefix(1).uppercased() + text.dropFirst() }
    public static func human(_ text: String) -> String { text.replacingOccurrences(of: "_", with: " ").replacingOccurrences(of: ".", with: " ") }

    public static func label(_ key: String) -> String {
        if let known = labels[key] ?? actions[key] { return known }
        for suffix in ["_minor", "_usd", "_at"] where key.hasSuffix(suffix) { return sentence(human(String(key.dropLast(suffix.count)))) }
        return sentence(human(key))
    }

    public static func action(_ action: String) -> String {
        actions[action] ?? sentence(action.split(separator: ".").reversed().joined(separator: " ").replacingOccurrences(of: "_", with: " "))
    }

    public static func system(_ provider: String?) -> String { provider.map { systems[$0] ?? sentence(human($0)) } ?? "The provider" }

    /// Where a write goes or went. Nil when the record never leaves Gluons.
    public static func place(_ environment: String?) -> String? { environment.flatMap { places[$0] } }
    public static func topic(_ kind: String) -> String { topics[kind] ?? sentence(human(kind)) }
    public static func lineProblem(_ code: String) -> String { lineProblems[code] ?? "Check this line." }

    public static func amount(minor: Int64, currency: String = "USD") -> String {
        let formatter = NumberFormatter()
        formatter.numberStyle = .currency
        formatter.currencyCode = currency
        let digits = max(0, formatter.maximumFractionDigits)
        let value = Decimal(minor) / pow(Decimal(10), digits)
        return value.formatted(.currency(code: currency).precision(.fractionLength(digits)))
    }

    /// A price as a shop writes it: $29, not US$29.00.
    public static func money(_ value: Decimal, currency: String = "USD") -> String {
        var whole = Decimal(), exact = value
        NSDecimalRound(&whole, &exact, 0, .plain)
        return value.formatted(.currency(code: currency).presentation(.narrow).precision(.fractionLength(whole == value ? 0 : 2)))
    }
    public static func money(_ text: String, currency: String = "USD") -> String {
        Decimal(string: text, locale: Locale(identifier: "en_US_POSIX")).map { money($0, currency: currency) } ?? text
    }

    public static func dollars(_ value: Decimal) -> String { value.formatted(.currency(code: "USD").precision(.fractionLength(2...4))) }
    public static func dollars(_ text: String?) -> String? { text.flatMap { Decimal(string: $0, locale: Locale(identifier: "en_US_POSIX")) }.map { dollars($0) } }
    public static func when(_ date: Date?) -> String { date?.formatted(date: .abbreviated, time: .shortened) ?? "Not yet" }

    public static func ago(_ date: Date, now: Date = Date()) -> String {
        let minutes = max(0, Int((now.timeIntervalSince(date) / 60).rounded()))
        if minutes < 1 { return "just now" }
        if minutes < 60 { return "\(minutes)m" }
        let hours = Int((Double(minutes) / 60).rounded())
        if hours < 24 { return "\(hours)h" }
        let days = Int((Double(hours) / 24).rounded())
        return days < 7 ? "\(days)d" : date.formatted(.dateTime.month(.abbreviated).day())
    }

    /// One line of a task's history, as someone would say it.
    public static func event(_ event: RunEvent) -> String {
        let action = event.data?["action"]?.string.map { Words.action($0).lowercased() } ?? "an action"
        switch event.type {
        case "run.created": return "Request received"
        case "run.running": return "Work started"
        case "run.completed": return "Finished"
        case "run.failed": return "Stopped with a problem"
        case "action.waiting_approval": return "Asked for approval: \(action)"
        case "action.executed": return "\(event.data?["verified"]?.bool == true ? "Sent and confirmed" : "Sent, not confirmed yet"): \(action)"
        case "step.completed": if let node = event.data?["node"]?.string { return "Done: \(human(node))" }
        default: break
        }
        return sentence(human(event.type))
    }
}

/// How sure Gluons is that a write happened. Only a matching readback counts as confirmed.
public struct ReceiptSummary: Equatable, Sendable {
    public enum Tone: Sendable { case confirmed, attention, refused, neutral }
    public let state: String
    public let tone: Tone
    public let explanation: String

    public init(_ receipt: Receipt) {
        let system = Words.system(receipt.provider)
        if receipt.verified {
            self.init("Confirmed", .confirmed, "Gluons read it back from \(system) on \(Words.when(receipt.verifiedAt)).")
            return
        }
        switch receipt.status {
        case "preview": self.init("Preview only", .neutral, "Nothing was sent. This is what would have happened.")
        case "not_applied": self.init("Did not happen", .neutral, "\(system) did not make this change.")
        case "failed": self.init("Refused by the provider", .refused, "\(system) refused this. Nothing was changed.")
        case "pending": self.init("Checking", .neutral, "Waiting for \(system) to answer.")
        case "closed_unverified": self.init("Closed without confirmation", .neutral, "Someone closed this. Gluons never confirmed that it happened.")
        case "mismatch": self.init("Doesn't match", .attention, "The record exists, but it doesn't match what was approved.")
        default:
            self.init("Not confirmed", .attention, "\(system) has not confirmed this yet. Gluons checks before it tries again, so it cannot happen twice.")
        }
    }

    private init(_ state: String, _ tone: Tone, _ explanation: String) {
        self.state = state
        self.tone = tone
        self.explanation = explanation
    }
}
