import GluonsKit
import SwiftUI

/// The authenticator code, and the ways back in for someone who lost theirs.
struct SecondStepView: View {
    @Environment(AppModel.self) private var model
    @Environment(\.passkeyWindow) private var window
    @State private var change = Change()
    @State private var code = ""
    @State private var isLost = false
    @State private var factor: FactorStatus?
    @FocusState private var isFocused: Bool

    var body: some View {
        SignInPage {
            Text("Enter your code").font(.title.weight(.bold)).accessibilityAddTraits(.isHeader)
            Text("Open your authenticator app and enter the 6-digit code for Gluons. A recovery code works too.").foregroundStyle(Color.ink2)
            TextField("Authenticator or recovery code", text: $code).accessibilityLabel("Authenticator or recovery code")
                .textContentType(.oneTimeCode).autocorrectionDisabled().focused($isFocused).onSubmit(verify).onAppear { isFocused = true }
                .accessibilityIdentifier("second-code")
            Button("Continue", action: verify).buttonStyle(.primaryWide).disabled(change.isBusy || trimmed.count < 6)
            Outcome(change: change)
            if isLost { recovery } else { Button("I can't use my authenticator") { isLost = true; Task { await readFactor() } }.buttonStyle(.borderless) }
            Button("Sign out") { Task { await model.signOut() } }.buttonStyle(.borderless)
        }
    }

    private var trimmed: String { code.trimmingCharacters(in: .whitespacesAndNewlines) }

    private func verify() {
        guard trimmed.count >= 6 else { return }
        Task {
            await change.run { try await model.signIn { try await model.account.verifySecondStep(trimmed) } }
            code = ""
        }
    }

    private func readFactor() async { await change.run { factor = try await model.account.factor() } }

    @ViewBuilder private var recovery: some View {
        Divider()
        option("Recovery code", "Enter one in the box above. Each code works once.")
        if let factor {
            if factor.hasPasskey, factor.passkeyCanReset || PasskeyAvailability.isAvailable {
                option("Passkey", "It can remove the lost authenticator right away.")
                Button("Remove it with my passkey") { finish {
                    if !factor.passkeyCanReset {
                        let challenge = try await model.account.passkeySignInChallenge()
                        try await model.account.finishPasskeySignIn(try await PasskeyPrompt(window: window()).signIn(challenge, host: model.configuration.passkeyHost))
                    }
                    try await model.account.turnOffAuthenticator(code: nil)
                } }.buttonStyle(.secondary)
            }
            if let waiting = factor.recovery {
                if waiting.ready {
                    option("The wait is over", "Remove the lost authenticator before \(Words.when(waiting.expiresAt)).")
                    if factor.mailboxProved { Button("Remove it and continue") { finish { try await model.account.finishRecovery() } }.buttonStyle(.primary) } else { emailFirst }
                } else {
                    option("Account recovery has started", "Come back after \(Words.when(waiting.readyAt)) and sign in with an email code to finish it.")
                }
            } else {
                option("Neither", "Your email can do it after 3 days. We write to you when it starts, and anyone who still has the authenticator can stop it.")
                if factor.mailboxProved {
                    Button("Start account recovery") { Task { await change.run {
                        try await model.account.startRecovery()
                        self.factor = try await model.account.factor()
                    } } }.buttonStyle(.secondary)
                } else { emailFirst }
            }
        }
    }

    private var emailFirst: some View { Button("Sign in with an email code first") { Task { await model.signOut() } }.buttonStyle(.secondary) }

    private func option(_ title: String, _ text: String) -> some View {
        VStack(alignment: .leading, spacing: 2) {
            Text(title).fontWeight(.semibold)
            Text(text).font(.callout).foregroundStyle(Color.ink2).fixedSize(horizontal: false, vertical: true)
        }
    }

    private func finish(_ work: @escaping () async throws -> Void) { Task { await change.run { try await model.signIn(work) } } }
}

/// Some servers ask owners for a second sign-in step before their business opens.
struct ProtectView: View {
    @Environment(AppModel.self) private var model
    let business: String

    var body: some View {
        ScrollView {
            VStack(alignment: .leading, spacing: 16) {
                BrandMark()
                Text("Protect \(business.isEmpty ? "your business" : business) first.").font(.title.weight(.bold)).accessibilityAddTraits(.isHeader)
                Text("Owners approve spending here, so signing in takes a second step. Pick one. It takes about a minute.").foregroundStyle(Color.ink2)
                Card { PasskeySection(continuesWithPasskey: true) }
                Card { AuthenticatorSection() }
                Flow(endsAtEdge: true) {
                    Button("Switch business") { model.changeBusiness() }
                    Button("Sign out") { Task { await model.signOut() } }
                }
                .buttonStyle(.borderless)
            }
            .frame(maxWidth: 520).padding(20).frame(maxWidth: .infinity)
        }
        .background(Color.canvas)
    }
}
