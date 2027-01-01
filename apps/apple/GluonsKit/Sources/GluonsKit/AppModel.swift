import Foundation
import Observation

/// Who is signed in and which business is open. One per app, shared by every window.
@MainActor @Observable
public final class AppModel {
    public enum Phase: Equatable {
        case starting
        /// Signed in, but the server can't be reached. The sign-in is kept.
        case unreachable(String)
        case signedOut
        case needsCode
        case chooseBusiness
        case needsSecondFactor(business: String)
        case ready(Organization)
    }

    public private(set) var phase: Phase = .starting
    public private(set) var session: SessionInfo?
    /// Said once on the sign-in screen, such as why someone is there.
    public var signedOutNotice: String?
    /// Where a link or an alert asked to go. Kept until a business is open.
    public private(set) var destination: Destination?
    /// Counts up when a change here should make every screen read again.
    public private(set) var revision = 0

    public let client: APIClient
    public let account: AccountAPI
    public nonisolated var configuration: ServerConfiguration { client.configuration }
    /// Runs before the sign-in ends, while the server still accepts it.
    public var beforeSignOut: (@MainActor () async -> Void)?
    private var refreshes = 0

    public init(client: APIClient) {
        self.client = client
        account = AccountAPI(client: client)
    }

    public var organization: Organization? { if case .ready(let organization) = phase { organization } else { nil } }
    public var business: BusinessAPI? { organization.map { BusinessAPI(client: client, id: $0.id) } }

    /// Asks the server who is signed in. Only the server's own answer signs anyone out; a bad connection never does.
    public func refresh() async {
        refreshes += 1
        let turn = refreshes
        guard await client.hasSession else { return settle(.signedOut, session: nil, turn: turn) }
        do {
            let info = try await account.session()
            if info.mfaPending { return settle(.needsCode, session: info, turn: turn) }
            guard let active = info.organizations.first(where: { $0.id == info.activeOrganizationId }) else { return settle(.chooseBusiness, session: info, turn: turn) }
            if info.ownerSecondFactorRequired == true, info.secondFactor != true, active.role == "owner" {
                return settle(.needsSecondFactor(business: active.name), session: info, turn: turn)
            }
            settle(.ready(try await account.currentBusiness()), session: info, turn: turn)
        } catch is CancellationError {
            return
        } catch let error as APIError where error.isSignedOut {
            // The client has dropped the sign-in that was refused. One it still has is newer, and its own refresh follows.
            if await client.hasSession { return }
            if turn == refreshes, phase != .signedOut { signedOutNotice = signedOutNotice ?? "Your sign-in ended. Sign in again to continue." }
            settle(.signedOut, session: nil, turn: turn)
        } catch let error as APIError where error.code == "SECOND_FACTOR_REQUIRED" {
            settle(.needsSecondFactor(business: ""), session: session, turn: turn)
        } catch {
            // Keep what is on screen. Someone reading an approval in a tunnel should not lose it.
            if turn == refreshes, organization == nil { phase = .unreachable(error.localizedDescription) }
        }
    }

    private func settle(_ next: Phase, session info: SessionInfo?, turn: Int) {
        guard turn == refreshes else { return }
        session = info
        if next != .signedOut { signedOutNotice = nil }
        if next != phase { phase = next }
        revision += 1
    }

    /// Something was decided or changed, so every screen reads again.
    public func changed() { revision += 1 }

    /// Every screen reports its failures here, so an ended sign-in or a switched business is noticed wherever it shows first.
    public func noticed(_ error: any Error) async {
        guard let error = error as? APIError else { return }
        if error.isSignedOut || ["MFA_REQUIRED", "ORG_REQUIRED", "ORG_CHANGED", "SECOND_FACTOR_REQUIRED"].contains(error.code) { await refresh() }
    }

    public func signIn(_ work: () async throws -> Void) async throws {
        signedOutNotice = nil
        try await work()
        await refresh()
    }

    public func signOut() async {
        await beforeSignOut?()
        // Without a connection the server keeps the sign-in until it runs out, and the person should know.
        var notice: String?
        do { try await account.signOut() }
        catch let error as APIError where error.isSignedOut { }
        catch { notice = "You're signed out on this device. Gluons couldn't be reached, so end this sign-in under Account security when you're back online." }
        await forget(notice: notice)
    }

    /// Clears this device after the server ended the sign-in, such as when an account closes.
    public func forget(notice: String?) async {
        await client.forget()
        destination = nil
        signedOutNotice = notice
        await refresh()
    }

    public func open(business id: String) async throws {
        try await account.select(id)
        await refresh()
    }

    public func changeBusiness() {
        guard session != nil else { return }
        refreshes += 1
        phase = .chooseBusiness
    }

    // Links and alerts

    public func open(_ destination: Destination) { self.destination = destination }
    public func open(url: URL) { if let destination = Destination(url: url, configuration: configuration) { self.destination = destination } }

    public func open(_ message: PushMessage) async {
        if message.organizationId != organization?.id {
            if session == nil { await refresh() }
            // An alert can only name a business this person already belongs to.
            guard session?.organizations.contains(where: { $0.id == message.organizationId }) == true else { return }
            if message.organizationId != organization?.id { do { try await open(business: message.organizationId) } catch { return } }
        }
        destination = message.destination
    }

    /// Hands the waiting destination to the screen that will show it, once.
    public func takeDestination() -> Destination? {
        guard organization != nil else { return nil }
        defer { destination = nil }
        return destination
    }
}
