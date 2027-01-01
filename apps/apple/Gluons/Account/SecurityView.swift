import CoreImage.CIFilterBuiltins
import GluonsKit
import SwiftUI

struct SecurityView: View {
    @Environment(AppModel.self) private var model
    @State private var loader = Loader<SessionList>()
    @State private var change = Change()

    var body: some View {
        Page {
            Card { PasskeySection(continuesWithPasskey: false) }
            Card { AuthenticatorSection() }
            Card {
                Text("Where you're signed in").font(.headline).accessibilityAddTraits(.isHeader)
                Outcome(change: change)
                if let list = loader.value { ForEach(list.sessions) { session in
                    Divider()
                    HStack(alignment: .firstTextBaseline) {
                        VStack(alignment: .leading, spacing: 2) {
                            Text(session.name).fontWeight(.medium)
                            Text([session.ip, session.lastSeenAt.map { "last used \(Words.when($0))" } ?? "signed in \(Words.when(session.createdAt))"].compactMap { $0 }.joined(separator: " · ")).font(.caption).foregroundStyle(Color.ink2)
                        }
                        Spacer()
                        if session.id == list.current { Badge("This one", tone: .action) } else {
                            Button("Sign out", role: .destructive) { Task { await change.run("Signed out there.", model: model) { try await model.account.endSession(session.id); model.changed() } } }
                                .buttonStyle(.borderless).disabled(change.isBusy).accessibilityLabel("Sign out \(session.name)")
                        }
                    }
                } }
            }
        }
        .pageTitle("Account security")
        .loads(loader) { _ in try await model.account.sessions() }
    }
}

struct PasskeySection: View {
    @Environment(AppModel.self) private var model
    @Environment(\.passkeyWindow) private var window
    /// At the second-step gate, signing in with the passkey opens the business.
    let continuesWithPasskey: Bool
    @State private var status: PasskeyStatus?
    @State private var change = Change()
    @State private var asksToRemove = false

    var body: some View {
        VStack(alignment: .leading, spacing: 10) {
            Text("Passkey").font(.headline).accessibilityAddTraits(.isHeader)
            Text(status?.enrolled == true ? "On. Your face, fingerprint or device passcode signs you in and signs spending approvals." : "Your face, fingerprint or device passcode, instead of a code.").font(.callout).foregroundStyle(Color.ink2)
            if !PasskeyAvailability.isAvailable { Text("This copy of Gluons was built without an Apple Developer team, so it can't use passkeys. Gluons Web can.").font(.callout).foregroundStyle(Color.attention) }
            else if let status {
                if !status.enrolled, status.available { Button("Add a passkey") { run("Your passkey is ready.") { try await add() } }.buttonStyle(.secondary) }
                if status.enrolled, continuesWithPasskey { Button("Continue with my passkey") { run(nil) { try await signIn() } }.buttonStyle(.primary) }
                if status.recoveryAvailable { Button("Remove lost passkey") { asksToRemove = true }.buttonStyle(.destructive) }
                else if status.enrolled, !continuesWithPasskey { Text("If you lost your passkey, sign in with a fresh email code to remove it.").font(.caption).foregroundStyle(Color.ink2) }
                if !status.available { Text("Passkeys aren't set up on this server yet.").font(.callout).foregroundStyle(Color.ink2) }
            }
            Outcome(change: change)
        }
        .disabled(change.isBusy)
        .task { await change.run { status = try await model.account.passkeyStatus() } }
        .confirmationDialog("Remove the saved passkey?", isPresented: $asksToRemove, titleVisibility: .visible) {
            Button("Remove passkey", role: .destructive) { run("Removed.") { try await model.account.removeLostPasskey() } }
        } message: { Text("Your other devices and browsers are signed out too.") }
    }

    private func add() async throws {
        let challenge = try await model.account.passkeyEnrollmentChallenge()
        try await model.account.finishPasskeyEnrollment(try await PasskeyPrompt(window: window()).enroll(challenge, host: model.configuration.passkeyHost))
    }

    private func signIn() async throws {
        let business = model.session?.activeOrganizationId
        let challenge = try await model.account.passkeySignInChallenge()
        try await model.account.finishPasskeySignIn(try await PasskeyPrompt(window: window()).signIn(challenge, host: model.configuration.passkeyHost))
        // A passkey starts a new sign-in, which has no business open yet.
        if let business { try await model.account.select(business) }
        await model.refresh()
    }

    private func run(_ done: String?, _ work: @escaping () async throws -> Void) {
        Task { await change.run(done, model: model) {
            try await work()
            status = try? await model.account.passkeyStatus()
        } }
    }
}

struct AuthenticatorSection: View {
    @Environment(AppModel.self) private var model
    @State private var factor: FactorStatus?
    @State private var setup: AuthenticatorSetup?
    @State private var codes: [String] = []
    @State private var asking: Question?
    @State private var code = ""
    @State private var change = Change()

    private enum Question: CaseIterable, Identifiable {
        case replace, codes, turnOff
        var id: Self { self }
        var title: String { switch self { case .replace: "Change authenticator"; case .codes: "Get new recovery codes"; case .turnOff: "Turn off" } }
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 10) {
            Text("Authenticator app").font(.headline).accessibilityAddTraits(.isHeader)
            if let factor {
                Text(factor.enabled ? "On since \(Words.when(factor.enabledAt)) · \(factor.recoveryCodesLeft ?? 0) recovery codes left" : "Off. A code from your phone keeps others out, even with your password.").font(.callout).foregroundStyle(Color.ink2)
                if let recovery = factor.recovery {
                    Label("Someone started account recovery. It could remove your authenticator from \(Words.when(recovery.readyAt)). If this was not you, stop it.", systemImage: "exclamationmark.shield.fill").font(.callout).foregroundStyle(Color.attention)
                    Button("Stop it") { run("Account recovery is stopped.") { try await model.account.stopRecovery() } }.buttonStyle(.primary)
                }
                if factor.enabled, let left = factor.recoveryCodesLeft, left <= 2, codes.isEmpty { Text("Only \(left) recovery \(left == 1 ? "code is" : "codes are") left. Get new ones before you need them.").font(.callout).foregroundStyle(Color.attention) }
                if !codes.isEmpty { recoveryCodes } else if let setup { steps(setup) } else if !factor.enabled {
                    Button("Set up authenticator") { run(nil) { setup = try await model.account.beginAuthenticator() } }.buttonStyle(.secondary).accessibilityIdentifier("set-up-authenticator")
                } else if let asking { prove(asking, factor) } else { Flow { ForEach(Question.allCases) { question in Button(question.title) { asking = question; code = "" }.buttonStyle(SecondaryButton(tone: question == .turnOff ? .danger : .action)) } } }
            }
            Outcome(change: change)
        }
        .disabled(change.isBusy)
        .task { await change.run { factor = try await model.account.factor() } }
    }

    private func steps(_ setup: AuthenticatorSetup) -> some View {
        VStack(alignment: .leading, spacing: 10) {
            Text("1. Scan this with your authenticator app, or open it on this device.").font(.callout)
            if let image = Self.square(setup.otpauthUri) { Image(decorative: image, scale: 1).interpolation(.none).resizable().scaledToFit().frame(width: 180, height: 180).padding(8).background(.white, in: .rect(cornerRadius: 12)).accessibilityElement().accessibilityLabel("QR code for your authenticator app") }
            if let url = URL(string: setup.otpauthUri), url.scheme == "otpauth" { Link("Open it on this device", destination: url).font(.callout) }
            LabeledContent("Setup key") { Text(verbatim: setup.secret).font(.callout.monospaced()).textSelection(.enabled) }
            Text("2. Enter the 6-digit code the app shows. Nothing changes until it works.").font(.callout)
            codeField
            HStack {
                Button("Confirm") { run(setup.ticket == nil ? "Authenticator on. Save the recovery codes now." : "Your new authenticator is in use. The old one no longer works.") {
                    codes = try await (setup.ticket == nil ? model.account.confirmAuthenticator(code) : model.account.confirmReplacement(ticket: setup.ticket ?? "", code: code)).recoveryCodes
                    self.setup = nil
                } }.buttonStyle(.primary).disabled(code.count < 6)
                Button("Not now") { self.setup = nil }.buttonStyle(.borderless)
            }
        }
    }

    private var recoveryCodes: some View {
        VStack(alignment: .leading, spacing: 10) {
            Text("Recovery codes, shown once").fontWeight(.semibold)
            Text("Each one signs you in once if your phone is lost. Keep them somewhere other than this phone.").font(.callout).foregroundStyle(Color.ink2)
            LazyVGrid(columns: [GridItem(.adaptive(minimum: 140), alignment: .leading)], alignment: .leading, spacing: 6) { ForEach(codes, id: \.self) { Text(verbatim: $0).font(.body.monospaced()).textSelection(.enabled) } }
            Flow {
                ShareLink(item: codes.joined(separator: "\n")) { Label("Save them", systemImage: "square.and.arrow.up") }.buttonStyle(.secondary)
                Button("I saved them") {
                    codes = []
                    // At the second-step gate, this is the moment the business can open.
                    Task { await model.refresh() }
                }.buttonStyle(.primary)
            }
        }
    }

    private func prove(_ question: Question, _ factor: FactorStatus) -> some View {
        VStack(alignment: .leading, spacing: 10) {
            Text("Code from your authenticator, or a recovery code").font(.callout)
            codeField
            Flow {
                Button(question.title) { answer(question, code: code) }.buttonStyle(SecondaryButton(tone: question == .turnOff ? .danger : .action)).disabled(code.count < 6)
                if factor.passkeyCanReset, question != .codes { Button("Use my passkey sign-in") { answer(question, code: nil) }.buttonStyle(.secondary) }
                Button("Not now") { asking = nil }.buttonStyle(.borderless)
            }
        }
    }

    private var codeField: some View {
        TextField("Authenticator code", text: $code, prompt: Text("123456")).accessibilityLabel("Authenticator code").textContentType(.oneTimeCode).autocorrectionDisabled().textFieldStyle(.roundedBorder).font(.body.monospacedDigit()).frame(maxWidth: 260).accessibilityIdentifier("authenticator-code")
    }

    private func answer(_ question: Question, code: String?) {
        switch question {
        case .replace: run(nil) { setup = try await model.account.replaceAuthenticator(code: code); asking = nil }
        case .codes: run("New recovery codes are ready. The old ones no longer work.") { codes = try await model.account.newRecoveryCodes(code: code ?? "").recoveryCodes; asking = nil }
        case .turnOff: run("The authenticator is off, and your other sessions are signed out.") { try await model.account.turnOffAuthenticator(code: code); asking = nil; model.changed() }
        }
    }

    private func run(_ done: String?, _ work: @escaping () async throws -> Void) {
        Task {
            await change.run(done, model: model) {
                try await work()
                factor = try await model.account.factor()
            }
            code = ""
        }
    }

    private static func square(_ text: String) -> CGImage? {
        let filter = CIFilter.qrCodeGenerator()
        filter.message = Data(text.utf8)
        filter.correctionLevel = "M"
        return filter.outputImage.flatMap { CIContext().createCGImage($0, from: $0.extent) }
    }
}
