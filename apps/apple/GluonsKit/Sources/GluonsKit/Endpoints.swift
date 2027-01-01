import Foundation

/// The signed-in person: signing in, protecting the account and closing it. None of this belongs to one business.
public struct AccountAPI: Sendable {
    let client: APIClient
    public init(client: APIClient) { self.client = client }

    // Signing in
    public func session() async throws -> SessionInfo { try await client.send(.get, "/v1/auth/session") }
    public func demo() async throws -> DemoStatus { try await client.send(.get, "/v1/demo") }
    public func demoSignIn() async throws { try await client.send(.post, "/v1/demo/sign-in") }
    public func requestEmailCode(_ email: String) async throws -> String {
        struct Reply: Decodable, Sendable { let challengeId: String }
        return try await client.send(.post, "/v1/auth/email-code/request", body: ["email": .string(email)], as: Reply.self).challengeId
    }
    public func signIn(email: String, code: String, challenge: String) async throws {
        try await client.send(.post, "/v1/auth/email-code/verify", body: ["email": .string(email), "code": .string(code), "challenge_id": .string(challenge)])
    }
    public func signIn(email: String, password: String) async throws {
        try await client.send(.post, "/v1/auth/login", body: ["email": .string(email), "password": .string(password)])
    }
    public func verifySecondStep(_ code: String) async throws { try await client.send(.post, "/v1/auth/mfa/verify", body: ["code": .string(code)]) }
    public func signOut() async throws { try await client.send(.post, "/v1/auth/logout") }

    // Passkeys
    public func passkeyStatus() async throws -> PasskeyStatus { try await client.send(.get, "/v1/auth/passkey") }
    public func passkeySignInChallenge() async throws -> PasskeyChallenge { try await client.send(.post, "/v1/auth/passkey/sign-in/options") }
    public func finishPasskeySignIn(_ proof: JSONValue) async throws { try await client.send(.post, "/v1/auth/passkey/sign-in/finish", body: proof) }
    public func passkeyEnrollmentChallenge() async throws -> PasskeyChallenge { try await client.send(.post, "/v1/auth/passkey/enrollment/options") }
    public func finishPasskeyEnrollment(_ proof: JSONValue) async throws { try await client.send(.post, "/v1/auth/passkey/enrollment/finish", body: proof) }
    public func removeLostPasskey() async throws { try await client.send(.post, "/v1/auth/passkey/recover") }

    // Authenticator app
    public func factor() async throws -> FactorStatus { try await client.send(.get, "/v1/auth/mfa") }
    public func beginAuthenticator() async throws -> AuthenticatorSetup { try await client.send(.post, "/v1/auth/mfa/enroll") }
    public func confirmAuthenticator(_ code: String) async throws -> RecoveryCodes { try await client.send(.post, "/v1/auth/mfa/confirm", body: ["code": .string(code)]) }
    public func replaceAuthenticator(code: String?) async throws -> AuthenticatorSetup {
        try await client.send(.post, "/v1/auth/mfa/replace", body: ["code": code.map(JSONValue.string) ?? .null])
    }
    public func confirmReplacement(ticket: String, code: String) async throws -> RecoveryCodes {
        try await client.send(.post, "/v1/auth/mfa/replace/confirm", body: ["ticket": .string(ticket), "code": .string(code)])
    }
    public func newRecoveryCodes(code: String) async throws -> RecoveryCodes { try await client.send(.post, "/v1/auth/mfa/recovery-codes", body: ["code": .string(code)]) }
    public func turnOffAuthenticator(code: String?) async throws { try await client.send(.post, "/v1/auth/mfa/turn-off", body: ["code": code.map(JSONValue.string) ?? .null]) }
    public func startRecovery() async throws { try await client.send(.post, "/v1/auth/mfa/recovery") }
    public func finishRecovery() async throws { try await client.send(.post, "/v1/auth/mfa/recovery/finish") }
    public func stopRecovery() async throws { try await client.send(.delete, "/v1/auth/mfa/recovery") }

    // Other sign-ins, alerts on this device, and the account itself
    public func sessions() async throws -> SessionList { try await client.send(.get, "/v1/auth/sessions") }
    public func endSession(_ id: String) async throws { try await client.send(.delete, "/v1/auth/sessions/\(id)") }
    public func device() async throws -> DeviceStatus { try await client.send(.get, "/v1/auth/device") }
    @discardableResult public func registerDevice(token: String, platform: String, environment: String, version: String) async throws -> DeviceStatus {
        try await client.send(.put, "/v1/auth/device", body: ["token": .string(token), "platform": .string(platform), "environment": .string(environment), "app_version": .string(version)])
    }
    @discardableResult public func unregisterDevice() async throws -> DeviceStatus { try await client.send(.delete, "/v1/auth/device") }
    public func status() async throws -> AccountStatus { try await client.send(.get, "/v1/auth/account") }
    public func export() async throws -> Data { try await client.data(.post, "/v1/auth/account/export") }
    public func close(confirming email: String) async throws { try await client.send(.post, "/v1/auth/account/close", body: ["confirm_email": .string(email)]) }

    // Choosing a business
    public func select(_ organization: String) async throws { try await client.send(.post, "/v1/organizations/\(organization)/select") }
    public func createBusiness(name: String, industry: String?, country: String?) async throws {
        try await client.send(.post, "/v1/organizations", body: ["name": .string(name), "industry": industry.map(JSONValue.string) ?? .null, "country": country.map(JSONValue.string) ?? .null])
    }
    public func currentBusiness() async throws -> Organization { try await client.send(.get, "/v1/organizations/current") }
}

/// One business. Every request names it, so a screen that is a moment old can never act on another business.
public struct BusinessAPI: Sendable {
    let client: APIClient
    public let id: String
    public init(client: APIClient, id: String) { self.client = client; self.id = id }

    private func get<Reply: Decodable & Sendable>(_ path: String, query: [String: String?] = [:]) async throws -> Reply {
        try await client.send(.get, path, query: query, organization: id)
    }

    // Feed
    public func feed(before cursor: String? = nil) async throws -> FeedPage { try await get("/v1/notifications", query: ["before": cursor]) }
    public func markRead(_ notice: String) async throws { try await client.send(.post, "/v1/notifications/\(notice)/read", organization: id) }
    public func acknowledge(_ notice: String) async throws { try await client.send(.post, "/v1/notifications/\(notice)/acknowledge", organization: id) }

    /// Gives one of the answers a post offered, and returns what that did in words.
    public func choose(_ choice: Notice.Choice, for notice: String) async throws -> String {
        struct Reply: Decodable, Sendable { let outcome: String }
        return try await client.send(.post, "/v1/notifications/\(notice)/choose", body: ["choice": .string(choice.id)], organization: id, as: Reply.self).outcome
    }

    // Live
    public func week() async throws -> WeekReport { try await get("/v1/reports/operational", query: ["period_days": "7"]) }
    public func automations() async throws -> [Automation] {
        struct Reply: Decodable, Sendable { let automations: [Automation] }
        return try await (get("/v1/automations") as Reply).automations
    }
    public func automation(_ automation: String) async throws -> Automation { try await get("/v1/automations/\(automation)") }
    public func runs(of automation: String) async throws -> [Run] {
        struct Reply: Decodable, Sendable { let runs: [Run] }
        return try await (get("/v1/automations/\(automation)/runs") as Reply).runs
    }
    public func evidence(of automation: String) async throws -> Evidence { try await get("/v1/automations/\(automation)/evidence") }
    public func run(_ run: String) async throws -> Run { try await get("/v1/runs/\(run)") }
    public func diagnosis(of run: String) async throws -> Diagnosis { try await get("/v1/runs/\(run)/diagnosis") }
    public func launchPlans() async throws -> [LaunchPlan] {
        struct Reply: Decodable, Sendable { let plans: [LaunchPlan] }
        return try await (get("/v1/business-launch/plans") as Reply).plans
    }
    public func store(for plan: String) async throws -> StorePreview { try await get("/v1/business-launch/plans/\(plan)/storefront") }
    public func pause(_ automation: Automation) async throws -> Disclosure { try await change(automation, "pause") }
    public func resume(_ automation: Automation) async throws -> Disclosure { try await change(automation, "resume") }
    public func cancel(_ automation: Automation) async throws -> Disclosure { try await change(automation, "cancel") }
    private func change(_ automation: Automation, _ action: String) async throws -> Disclosure {
        try await client.send(.post, "/v1/automations/\(automation.id)/\(action)", body: ["expected_version": .integer(Int64(automation.version))], organization: id)
    }
    public func pause(_ plan: LaunchPlan) async throws -> Disclosure {
        try await client.send(.post, "/v1/business-launch/plans/\(plan.id)/pause", body: ["expected_version": .integer(Int64(plan.version))], organization: id)
    }
    public func setEmergencyStop(_ active: Bool) async throws {
        try await client.send(.post, "/v1/organizations/current/emergency-stop", body: ["active": .bool(active)], organization: id)
    }

    // Approvals
    public func approvals(_ status: ApprovalStatus) async throws -> [Approval] {
        struct Reply: Decodable, Sendable { let approvals: [Approval] }
        return try await (get("/v1/approvals", query: ["status": status.rawValue]) as Reply).approvals
    }
    public func approval(_ approval: String) async throws -> Approval { try await get("/v1/approvals/\(approval)") }
    /// Nil when the review is not about an order.
    public func orderReview(for approval: String) async throws -> OrderReview? {
        do { return try await get("/v1/approvals/\(approval)/order") } catch let error as APIError where error.status == 404 { return nil }
    }
    /// The version is the one on screen, so a request that changed since then is refused instead of approved unseen.
    @discardableResult public func decide(_ approval: Approval, approve: Bool, reason: String? = nil, resolution: JSONValue? = nil) async throws -> Approval {
        var body: [String: JSONValue] = ["decision": approve ? "approve" : "deny", "expected_version": .integer(Int64(approval.version))]
        if let reason, !reason.isEmpty { body["reason"] = .string(reason) }
        if let resolution { body["resolution"] = resolution }
        return try await client.send(.post, "/v1/approvals/\(approval.id)/decide", body: .object(body), organization: id)
    }

    // Problems
    public func incidents(_ status: String) async throws -> [Incident] {
        struct Reply: Decodable, Sendable { let incidents: [Incident] }
        return try await (get("/v1/incidents", query: ["status": status]) as Reply).incidents
    }
    public func resolve(_ incident: Incident, note: String?) async throws {
        try await client.send(.post, "/v1/incidents/\(incident.id)/resolve", body: ["note": note.map(JSONValue.string) ?? .null], organization: id)
    }
    public func runAgain(_ incident: Incident) async throws { try await client.send(.post, "/v1/incidents/\(incident.id)/retry", organization: id) }
    public func unsettled() async throws -> [UnsettledAction] {
        struct Reply: Decodable, Sendable { let actions: [UnsettledAction] }
        return try await (get("/v1/actions/unresolved") as Reply).actions
    }
    public func check(_ action: UnsettledAction) async throws -> CheckResult { try await client.send(.post, "/v1/actions/\(action.receiptId)/check", organization: id) }
    public func sendAgain(_ action: UnsettledAction, note: String) async throws {
        try await client.send(.post, "/v1/actions/\(action.receiptId)/send-again", body: ["note": .string(note)], organization: id)
    }
    public func close(_ action: UnsettledAction, note: String) async throws {
        try await client.send(.post, "/v1/actions/\(action.receiptId)/close", body: ["note": .string(note)], organization: id)
    }

    // Connections and data
    public func connections() async throws -> [Connection] {
        struct Reply: Decodable, Sendable { let connections: [Connection] }
        return try await (get("/v1/connections") as Reply).connections
    }
    public func verify(_ connection: Connection) async throws { try await client.send(.post, "/v1/connections/\(connection.id)/verify", organization: id) }
    public func exportManifest() async throws -> ExportManifest { try await get("/v1/data-export") }
    public func exportPage(_ dataset: String, cursor: String?) async throws -> ExportPage {
        try await client.send(.post, "/v1/data-export/\(dataset)", body: ["limit": 1000, "cursor": cursor.map(JSONValue.string) ?? .null], organization: id)
    }

    /// Everything the server lets an owner take away, in the same file format as Gluons Web.
    public func exportEverything(name: String, progress: @Sendable (Int, Int) async -> Void) async throws -> Data {
        let manifest = try await exportManifest()
        var datasets: [String: JSONValue] = [:]
        for (at, dataset) in manifest.datasets.enumerated() {
            await progress(at, manifest.datasets.count)
            var records: [JSONValue] = [], cursor: String?
            repeat {
                try Task.checkCancellation()
                let page = try await exportPage(dataset.name, cursor: cursor)
                records += page.records
                cursor = page.nextCursor
            } while cursor != nil
            datasets[dataset.name] = .array(records)
        }
        let file: JSONValue = ["format": "gluons.business-export.v1", "business": .string(name), "exported_at": .string(Date().formatted(.iso8601)),
                               "not_included": manifest.notIncluded ?? .null, "limitations": manifest.limitations ?? .null, "datasets": .object(datasets)]
        return Data(file.prettyPrinted.utf8)
    }

    public func closeBusiness(confirming name: String, exportAcknowledged: Bool) async throws -> ClosingReport {
        try await client.send(.post, "/v1/organizations/current/delete-request", body: ["confirm_name": .string(name), "export_acknowledged": .bool(exportAcknowledged)], organization: id)
    }
}
