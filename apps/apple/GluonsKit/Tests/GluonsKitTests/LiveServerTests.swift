import CryptoKit
import Foundation
import Testing
@testable import GluonsKit

/// Runs against the real API and database started by `scripts/test_server.py`. Businesses are seeded through the real
/// order workflow with the labelled ERP simulator, one at a time because they share a worker. Skipped, and shown as skipped, when no server is running.
private let api = ProcessInfo.processInfo.environment["GLUONS_TEST_API"]
private let control = ProcessInfo.processInfo.environment["GLUONS_TEST_CONTROL"]

private struct World: Decodable, Sendable {
    let email, password, organization: String
    let secondOrganization, automation, finishedRun, lostRun: String?
    let approvals: [String: String]?
}

private func seed<Value: Decodable>(_ path: String, method: String = "POST") async throws -> Value {
    var request = URLRequest(url: URL(string: try #require(control) + path)!)
    request.httpMethod = method
    request.timeoutInterval = 90
    let (data, response) = try await URLSession.shared.data(for: request)
    try #require((response as? HTTPURLResponse)?.statusCode == 200, "\(String(decoding: data, as: UTF8.self))")
    return try Coding.decoder().decode(Value.self, from: data)
}

@MainActor private func newDevice(store: any CredentialStore = MemoryCredentialStore()) throws -> AppModel {
    let configuration = try ServerConfiguration(api: try #require(api), web: "http://localhost:3000", allowsLocalServer: true)
    return AppModel(client: APIClient(configuration: configuration, store: store, userAgent: "Gluons/1.0 (1) iPhone; iOS 26.0"))
}

@MainActor private func signedIn(_ world: World, store: any CredentialStore = MemoryCredentialStore()) async throws -> AppModel {
    let model = try newDevice(store: store)
    try await model.signIn { try await model.account.signIn(email: world.email, password: world.password) }
    if model.organization?.id != world.organization { try await model.open(business: world.organization) }
    try #require(model.organization?.id == world.organization)
    return model
}

@MainActor @Suite(.serialized, .enabled(if: api != nil && control != nil, "Start scripts/test_server.py and set GLUONS_TEST_API and GLUONS_TEST_CONTROL"))
struct LiveServerTests {
    @Test func aWrongPasswordIsRefusedAndARightOneOpensTheBusinessAndSurvivesARestart() async throws {
        let world: World = try await seed("/empty-world"), store = MemoryCredentialStore()
        let model = try newDevice(store: store)
        await model.refresh()
        #expect(model.phase == .signedOut)
        await #expect(throws: APIError.self) { try await model.signIn { try await model.account.signIn(email: world.email, password: "wrong-password-1") } }
        #expect(model.phase == .signedOut && store.load()?.cookies["gluons_session"] == nil)
        try await model.signIn { try await model.account.signIn(email: world.email, password: world.password) }
        if model.phase == .chooseBusiness { try await model.open(business: world.organization) }
        #expect(model.organization?.name == "Quiet Business" && model.organization?.role == "owner")
        let business = try #require(model.organization)
        #expect(Permission.allCases.allSatisfy { business.can($0) }, "every permission the app asks about is one the server knows")

        let reopened = try newDevice(store: store)
        await reopened.refresh()
        #expect(reopened.organization?.id == world.organization)
        await reopened.signOut()
        #expect(store.load() == nil && reopened.phase == .signedOut && reopened.signedOutNotice == nil)
        await model.refresh()
        #expect(model.phase == .signedOut, "the server ended it for every copy")
    }

    @Test func anEmailCodeWorksOnceAndOnlyOnTheDeviceThatAskedForIt() async throws {
        struct Code: Decodable { let code: String? }
        struct Person: Decodable { let email: String }
        let person: Person = try await seed("/new-person"), model = try newDevice(), other = try newDevice()
        let challenge = try await model.account.requestEmailCode(person.email)
        let code = try #require((try await seed("/email-code?to=\(person.email)", method: "GET") as Code).code)
        await #expect(throws: APIError.self) { try await other.account.signIn(email: person.email, code: code, challenge: challenge) }
        try await model.signIn { try await model.account.signIn(email: person.email, code: code, challenge: challenge) }
        #expect(model.phase == .chooseBusiness && model.session?.organizations.isEmpty == true)
        await #expect(throws: APIError.self) { try await model.account.signIn(email: person.email, code: code, challenge: challenge) }
        await #expect(throws: APIError.self) { try await model.account.createBusiness(name: "New Shop", industry: nil, country: "USA") }
        try await model.account.createBusiness(name: "New Shop", industry: nil, country: "us")
        await model.refresh()
        #expect(model.organization?.name == "New Shop" && model.organization?.country == "US")
    }

    @Test func everyScreenReadsWhatTheRealWorkflowWrote() async throws {
        let world: World = try await seed("/world"), model = try await signedIn(world), business = try #require(model.business)
        let feed = try await business.feed()
        #expect(feed.notifications.contains { $0.needsYou } && feed.notifications.allSatisfy { $0.link.map { Destination(path: $0) != nil } ?? true })
        let folded = FeedDay.group(feed.notifications, timeZone: try #require(model.organization).timeZone).flatMap(\.posts)
        #expect(folded.first { $0.newest.title.hasPrefix("Blank price") }?.entries.count == 2)

        let week = try await business.week()
        #expect(week.denominators.runs >= 5 && week.pendingApprovals == 3 && week.sales == nil, "orders typed into an ERP are not this business's own sales")
        let automation = try #require(try await business.automations().first)
        #expect(automation.id == world.automation && automation.isUnderWay && automation.canPause)
        let detail = try await business.automation(automation.id)
        #expect(detail.pendingApprovals?.count == 3 && (detail.runCounts?["completed"] ?? 0) >= 1)
        #expect(try await business.runs(of: automation.id).count == week.denominators.runs)
        #expect(try await business.launchPlans().isEmpty)
        #expect(try await business.connections().first?.environment == "simulator")

        let done = try await business.run(try #require(world.finishedRun)), written = try #require(done.receipts?.first { $0.verified })
        #expect(done.status == "completed" && Words.place(done.environment) == "Simulator" && ReceiptSummary(written).tone == .confirmed)
        #expect(done.events?.map(Words.event).contains("Finished") == true && written.providerObjectId != nil)
        #expect(try await business.evidence(of: automation.id).verifiedCount == 1)
        #expect(try await business.diagnosis(of: try #require(world.lostRun)).explanation?.whatHappened.isEmpty == false)

        let connection = try #require(try await business.connections().first)
        #expect(connection.isConnected && connection.accountConfirmed)
    }

    /// The labelled demo business, which is what an investor or a new owner sees first.
    @Test func aPriceSettledInTheFeedReachesTheStoreOnce() async throws {
        let model = try newDevice()
        try await model.signIn { try await model.account.demoSignIn() }
        let business = try #require(model.business), week = try await business.week(), sales = try #require(week.sales)
        #expect(sales.sample && sales.orders > 0 && sales.days().map(\.amount).reduce(0, +) == Decimal(string: sales.total), "the bars add up to the total")
        let plan = try #require(try await business.launchPlans().first(where: \.showsAStore)), before = try await business.store(for: plan.id)
        #expect(before.products.count == 3 && before.products.allSatisfy { $0.name.isEmpty == false && Decimal(string: $0.price) != nil })
        let post = try #require(try await business.feed().notifications.first { $0.choices?.isEmpty == false }), choices = try #require(post.choices)
        #expect(!(try await business.choose(choices[0], for: post.id)).isEmpty)
        #expect(!(try await business.choose(choices[0], for: post.id)).isEmpty, "a repeated tap changes nothing more")
        await #expect(throws: APIError.self, "a decided post can't be decided the other way") { try await business.choose(choices[1], for: post.id) }
        let after = try await business.store(for: plan.id), changed = after.products.filter(\.isYourPrice)
        #expect(changed.count == 1 && Words.money(changed[0].price) == "$32" && changed[0].id == post.designs?.first)
        let again = try #require(try await business.feed().notifications.first { $0.id == post.id })
        #expect(again.acknowledged && again.outcome?.isEmpty == false)
        await #expect(throws: APIError.self) { try await business.store(for: "lpl_someone_else") }
        await model.signOut()
    }

    @Test func anApprovalIsReadDecidedOnceAndWrittenOnce() async throws {
        struct Count: Decodable { let count: Int }
        struct Worked: Decodable { let jobs: Int }
        let world: World = try await seed("/world"), business = try #require(try await signedIn(world).business)
        let waiting = try await business.approvals(.pending)
        #expect(waiting.count == 3)
        let order = try #require(waiting.first { $0.kind != "review" })
        #expect(order.isPending && order.amount != nil && order.expiresAt > Date())
        let facts = Facts.read(order.recordsAfterPreview, currency: order.currency)
        guard case .table(let columns, let rows)? = facts.first(where: { $0.id == "lines" || $0.id == "items" })?.value ?? nil else { Issue.record("The items should read as a table: \(facts)"); return }
        #expect(!rows.isEmpty && !columns.contains { $0.contains("_") })
        #expect(try await business.orderReview(for: order.id) == nil, "this one is not a review")

        let before = (try await seed("/erp-orders", method: "GET") as Count).count
        try await business.decide(order, approve: true, reason: "Checked on my phone")
        await #expect(throws: APIError.self) { try await business.decide(order, approve: true) }
        await #expect(throws: APIError.self) { try await business.decide(order, approve: false) }
        _ = try await seed("/drain") as Worked
        #expect((try await seed("/erp-orders", method: "GET") as Count).count == before + 1)
        let settled = try await business.approval(order.id)
        #expect(!settled.isPending && settled.decisions?.first?.decision == "approve" && settled.decisions?.first?.reason == "Checked on my phone")

        let second = try #require(try await business.approvals(.pending).first { $0.kind != "review" })
        try await business.decide(second, approve: false)
        _ = try await seed("/drain") as Worked
        #expect((try await seed("/erp-orders", method: "GET") as Count).count == before + 1, "a denied order is never written")
        #expect(try await business.approvals(.denied).map(\.id) == [second.id])
    }

    @Test func anUnclearOrderIsCorrectedAndComesBackForApproval() async throws {
        struct Worked: Decodable { let jobs: Int }
        let world: World = try await seed("/world"), business = try #require(try await signedIn(world).business)
        let review = try await business.approval(try #require(world.approvals?["review"]))
        let order = try #require(try await business.orderReview(for: review.id))
        #expect(order.message.contains("2 tins of oil") && order.customer == "Harbor Bistro" && !order.duplicate)
        var draft = OrderDraft(order)
        #expect(!draft.wasReadCleanly && !draft.isComplete)
        #expect(draft.lines.count == 2 && draft.choices(for: draft.lines[0]).prefix(2).allSatisfy { $0.name.contains("Oil") })
        draft.lines[0].sku = "OIL-A"
        draft.lines[0].quantity = "2"
        #expect(draft.isComplete)
        try await business.decide(review, approve: true, resolution: draft.resolution)
        _ = try await seed("/drain") as Worked
        let ready = try #require(try await business.approvals(.pending).first { $0.runId == review.runId })
        #expect(ready.kind != "review" && ready.recordsAfterPreview?.prettyPrinted.contains("OIL-A") == true)
    }

    @Test func aLostWriteIsCheckedAndAStoppedJobRunsAgainOnce() async throws {
        let world: World = try await seed("/world"), business = try #require(try await signedIn(world).business)
        let action = try #require(try await business.unsettled().first)
        #expect(action.runId == world.lostRun && !action.explanation.isEmpty && !Facts.read(action.approved).isEmpty)
        await #expect(throws: APIError.self) { try await business.sendAgain(action, note: "It is not there") }
        #expect(try await business.check(action).result == "matches")
        #expect(try await business.unsettled().isEmpty)
        let stopped = try #require(try await business.incidents("open").first { $0.kind == "dead_letter" })
        #expect(stopped.canRunAgain)
        try await business.runAgain(stopped)
        #expect(try await business.incidents("resolved").first { $0.id == stopped.id }?.canRunAgain == false)
        await #expect(throws: APIError.self) { try await business.runAgain(stopped) }
    }

    @Test func pausingStoppingAndAcknowledgingTakeEffect() async throws {
        let world: World = try await seed("/world"), model = try await signedIn(world), business = try #require(model.business)
        let automation = try await business.automation(try #require(world.automation))
        #expect(try await business.pause(automation).disclosure?.isEmpty == false)
        await #expect(throws: APIError.self, "a screen from before the pause can't act") { try await business.pause(automation) }
        let paused = try await business.automation(automation.id)
        #expect(paused.canResume && !paused.canPause)
        _ = try await business.resume(paused)
        #expect(try await business.automation(automation.id).canPause)
        try await business.setEmergencyStop(true)
        await model.refresh()
        #expect(model.organization?.isStopped == true)
        try await business.setEmergencyStop(false)
        await model.refresh()
        #expect(model.organization?.isStopped == false)
        let alert = try #require(try await business.feed().notifications.first { $0.needsYou })
        try await business.markRead(alert.id)
        try await business.acknowledge(alert.id)
        let after = try #require(try await business.feed().notifications.first { $0.id == alert.id })
        #expect(after.read && after.acknowledged && !after.needsYou)
    }

    @Test func aScreenForOneBusinessCannotActOnAnother() async throws {
        let world: World = try await seed("/world"), model = try await signedIn(world), old = try #require(model.business)
        try await model.open(business: try #require(world.secondOrganization))
        #expect(model.organization?.name == "Second Business")
        let error = await #expect(throws: APIError.self) { _ = try await old.approvals(.pending) }
        #expect(error?.code == "ORG_CHANGED")
        let second = try #require(model.business)
        #expect(try await second.approvals(.pending).isEmpty)
        let stranger: World = try await seed("/empty-world")
        await #expect(throws: APIError.self) { try await model.open(business: stranger.organization) }
        #expect(model.organization?.name == "Second Business")
    }

    @Test func thisDeviceGetsAlertsUntilItSignsOut() async throws {
        struct Pushed: Decodable { struct Alert: Decodable { let aps: JSONValue; let gluons: JSONValue }; let alerts: [Alert] }
        struct Worked: Decodable { let pushed: Int }
        let world: World = try await seed("/world"), model = try await signedIn(world)
        #expect(try await model.account.device() == DeviceStatus(available: true, registered: false))
        await #expect(throws: APIError.self) { try await model.account.registerDevice(token: "not-a-token", platform: "ios", environment: "sandbox", version: "1.0 (1)") }
        let token = UUID().uuidString.replacingOccurrences(of: "-", with: "").lowercased() + String(repeating: "0", count: 32)
        #expect(try await model.account.registerDevice(token: token, platform: "ios", environment: "sandbox", version: "1.0 (1)").registered)
        _ = try await seed("/drain") as Worked
        #expect((try await seed("/pushed?organization=\(world.organization)", method: "GET") as Pushed).alerts.isEmpty, "a new device does not ring for what came before it")
        try await model.account.unregisterDevice()
        #expect(try await model.account.device().registered == false)
    }

    @Test func securityScreensWorkFromSetupToTurningItOff() async throws {
        let world: World = try await seed("/empty-world"), model = try await signedIn(world), account = model.account
        #expect(try await account.passkeyStatus() == PasskeyStatus(available: true, enrolled: false, recoveryAvailable: false))
        let challenge = try await account.passkeySignInChallenge()
        #expect(try PasskeyCoding.read(challenge, host: model.configuration.passkeyHost, enrolling: false).challenge.count == 32)
        #expect(try PasskeyCoding.read(try await account.passkeyEnrollmentChallenge(), host: "localhost", enrolling: true).userName == world.email)
        let setup = try await account.beginAuthenticator()
        await #expect(throws: APIError.self) { try await account.confirmAuthenticator("000000") }
        let codes = try await account.confirmAuthenticator(try oneTimeCode(setup.secret)).recoveryCodes
        #expect(codes.count >= 8)
        let enabled = try await account.factor()
        #expect(enabled.enabled && enabled.recoveryCodesLeft == codes.count && enabled.enabledAt != nil)

        let second = try newDevice()
        try await second.signIn { try await second.account.signIn(email: world.email, password: world.password) }
        #expect(second.phase == .needsCode)
        try await second.signIn { try await second.account.verifySecondStep(codes[0]) }
        #expect(second.phase != .needsCode && second.phase != .signedOut)
        let sessions = try await account.sessions()
        #expect(sessions.sessions.count == 2 && sessions.sessions.allSatisfy { $0.name == "Gluons app on iPhone" })
        try await account.endSession(try #require(sessions.sessions.first { $0.id != sessions.current }).id)
        await second.refresh()
        #expect(second.phase == .signedOut)
        try await account.turnOffAuthenticator(code: codes[1])
        #expect(try await account.factor().enabled == false)
    }

    @Test func dataCanBeTakenAwayAndEverythingCanBeClosedFromTheApp() async throws {
        let world: World = try await seed("/world"), model = try await signedIn(world), business = try #require(model.business)
        let file = try JSONDecoder().decode(JSONValue.self, from: try await business.exportEverything(name: "Harbor Foods") { _, _ in })
        #expect(file["format"] == "gluons.business-export.v1" && file["datasets"]?["approvals"]?.array?.isEmpty == false)
        #expect(file.prettyPrinted.contains("unit_price_minor"), "field names are kept")
        let mine = try JSONDecoder().decode(JSONValue.self, from: try await model.account.export())
        #expect(mine.prettyPrinted.contains(world.email))

        #expect(try await model.account.status().onlyOwnerOf.count == 2)
        let blocked = await #expect(throws: APIError.self) { try await model.account.close(confirming: world.email) }
        #expect(blocked?.code == "ONLY_OWNER" && blocked?.message.contains("Harbor Foods") == true)
        await #expect(throws: APIError.self) { _ = try await business.closeBusiness(confirming: "Wrong name", exportAcknowledged: true) }
        let report = try await business.closeBusiness(confirming: "Harbor Foods", exportAcknowledged: true)
        #expect(!report.notDone.isEmpty && !report.retained.isEmpty)
        await model.refresh()
        #expect(model.phase == .chooseBusiness && model.session?.organizations.map(\.name) == ["Second Business"])
        try await model.open(business: try #require(world.secondOrganization))
        let second = try #require(model.business)
        _ = try await second.closeBusiness(confirming: "Second Business", exportAcknowledged: true)
        await #expect(throws: APIError.self) { try await model.account.close(confirming: "someone@else.example") }
        try await model.account.close(confirming: world.email.uppercased())
        await model.forget(notice: "Your account is closed.")
        #expect(model.phase == .signedOut && model.signedOutNotice == "Your account is closed.")
        await #expect(throws: APIError.self) { try await model.account.signIn(email: world.email, password: world.password) }
    }

    @Test func theDemoIsLabelledAndFull() async throws {
        let model = try newDevice(), status = try await model.account.demo()
        #expect(status.enabled && status.label == "Demo data")
        try await model.signIn { try await model.account.demoSignIn() }
        let business = try #require(model.business)
        #expect(try await business.feed().notifications.count >= 7)
        #expect(try await business.connections().allSatisfy { $0.environment == "simulator" })
        _ = try await business.automations()
        _ = try await business.launchPlans()
    }
}

/// RFC 6238, as an authenticator app computes it.
func oneTimeCode(_ secret: String, at date: Date = Date()) throws -> String {
    let alphabet = Array("ABCDEFGHIJKLMNOPQRSTUVWXYZ234567")
    var bits = 0, value: UInt64 = 0, key = Data()
    for letter in secret.uppercased() where letter != "=" {
        let index = try #require(alphabet.firstIndex(of: letter))
        value = (value << 5 | UInt64(index)) & 0xFFFF
        bits += 5
        if bits >= 8 { bits -= 8; key.append(UInt8(truncatingIfNeeded: value >> UInt64(bits))) }
    }
    var counter = UInt64(date.timeIntervalSince1970 / 30).bigEndian
    let hash = Data(HMAC<Insecure.SHA1>.authenticationCode(for: Data(bytes: &counter, count: 8), using: SymmetricKey(data: key)))
    let offset = Int(hash[19] & 0xF)
    let number = hash[offset..<offset + 4].reduce(UInt32(0)) { $0 << 8 | UInt32($1) } & 0x7FFF_FFFF
    return String(format: "%06d", number % 1_000_000)
}

/// A passkey made in software. It signs what an iPhone or Mac would sign, so the server's real checks run on the
/// proof this app builds. It does not show that Apple's sheet appears; that needs a signed build.
struct SoftwarePasskey {
    let key = P256.Signing.PrivateKey()
    let credential = Data((0..<20).map { _ in UInt8.random(in: 0...255) })

    private func clientData(_ kind: String, _ challenge: Data, origin: String) -> Data {
        Data(#"{"type":"webauthn.\#(kind)","challenge":"\#(PasskeyCoding.encode(challenge))","origin":"\#(origin)","crossOrigin":false}"#.utf8)
    }
    private func authenticatorData(_ host: String, flags: UInt8, count: UInt8) -> Data {
        Data(SHA256.hash(data: Data(host.utf8))) + [flags, 0, 0, 0, count]
    }

    func enroll(_ challenge: PasskeyChallenge, host: String, origin: String) throws -> JSONValue {
        let request = try PasskeyCoding.read(challenge, host: host, enrolling: true)
        let point = key.publicKey.rawRepresentation
        // COSE ES256 key, then the CBOR envelope {"fmt": "none", "attStmt": {}, "authData": …}.
        var data = authenticatorData(host, flags: 0x45, count: 0)
        data.append(Data(count: 16))
        data.append(contentsOf: [0, UInt8(credential.count)])
        data.append(credential)
        data.append(contentsOf: [0xA5, 0x01, 0x02, 0x03, 0x26, 0x20, 0x01, 0x21, 0x58, 0x20])
        data.append(point.prefix(32))
        data.append(contentsOf: [0x22, 0x58, 0x20])
        data.append(point.suffix(32))
        var attestation = Data([0xA3, 0x63] + Array("fmt".utf8))
        attestation.append(contentsOf: [0x64] + Array("none".utf8))
        attestation.append(contentsOf: [0x67] + Array("attStmt".utf8))
        attestation.append(contentsOf: [0xA0, 0x68] + Array("authData".utf8))
        attestation.append(contentsOf: [0x58, UInt8(data.count)])
        attestation.append(data)
        return PasskeyCoding.enrollmentProof(challenge: challenge.challengeId, credential: credential, clientData: clientData("create", request.challenge, origin: origin), attestation: attestation)
    }

    func signIn(_ challenge: PasskeyChallenge, host: String, origin: String, user: String, verified: Bool = true) throws -> JSONValue {
        let client = clientData("get", try PasskeyCoding.read(challenge, host: host, enrolling: false).challenge, origin: origin)
        let data = authenticatorData(host, flags: verified ? 0x05 : 0x01, count: 1)
        let signature = try key.signature(for: data + Data(SHA256.hash(data: client))).derRepresentation
        return PasskeyCoding.signInProof(challenge: challenge.challengeId, credential: credential, clientData: client, authenticatorData: data, signature: signature, user: Data(user.utf8))
    }
}

extension LiveServerTests {
    @Test func theServerAcceptsThePasskeyProofThisAppBuildsAndRefusesAWrongOne() async throws {
        let world: World = try await seed("/empty-world"), model = try await signedIn(world), passkey = SoftwarePasskey(), web = "http://localhost:3000"
        let user = try #require(model.session?.user.id)
        await #expect(throws: APIError.self) {
            try await model.account.finishPasskeyEnrollment(try passkey.enroll(try await model.account.passkeyEnrollmentChallenge(), host: "localhost", origin: "https://evil.example"))
        }
        try await model.account.finishPasskeyEnrollment(try passkey.enroll(try await model.account.passkeyEnrollmentChallenge(), host: "localhost", origin: web))
        #expect(try await model.account.passkeyStatus().enrolled)

        let phone = try newDevice()
        for wrong in [try passkey.signIn(try await phone.account.passkeySignInChallenge(), host: "localhost", origin: "https://evil.example", user: user),
                      try passkey.signIn(try await phone.account.passkeySignInChallenge(), host: "localhost", origin: web, user: user, verified: false),
                      try SoftwarePasskey().signIn(try await phone.account.passkeySignInChallenge(), host: "localhost", origin: web, user: user)] {
            await #expect(throws: APIError.self) { try await phone.account.finishPasskeySignIn(wrong) }
        }
        try await phone.signIn { try await phone.account.finishPasskeySignIn(try passkey.signIn(try await phone.account.passkeySignInChallenge(), host: "localhost", origin: web, user: user)) }
        #expect(phone.session?.user.id == user && phone.session?.secondFactor == true)
    }
}
