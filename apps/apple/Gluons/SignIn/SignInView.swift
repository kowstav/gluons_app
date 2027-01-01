import GluonsKit
import SwiftUI

struct SignInView: View {
    @Environment(AppModel.self) private var model
    @Environment(\.passkeyWindow) private var window
    @State private var change = Change()
    @State private var email = ""
    @State private var password = ""
    @State private var code = ""
    @State private var challenge: String?
    @State private var usesPassword = false
    @State private var demo: DemoStatus?
    @FocusState private var focus: Field?
    private enum Field { case email, password, code }

    var body: some View {
        SignInPage {
            Text(challenge == nil ? "Sign in to Gluons" : "Check your email").font(.title.weight(.bold)).accessibilityAddTraits(.isHeader)
            if let notice = model.signedOutNotice { Label(notice, systemImage: "info.circle").font(.callout).foregroundStyle(Color.attention) }
            if let challenge { codeStep(challenge) } else { emailStep }
            Outcome(change: change)
            if let demo, demo.enabled, challenge == nil {
                Divider()
                Button("Open the \(demo.business ?? "sample") demo") { run { try await model.account.demoSignIn() } }.buttonStyle(.secondaryWide).disabled(change.isBusy).accessibilityIdentifier("demo")
                Text("A fictional business with offline simulators. Nothing real is contacted.").font(.footnote).foregroundStyle(Color.ink2)
            }
            Text("Your provider accounts stay yours. Connecting a service never grants permission to act.").font(.footnote).foregroundStyle(Color.ink2)
        }
        .task { demo = try? await model.account.demo() }
    }

    @ViewBuilder private var emailStep: some View {
        Text(usesPassword ? "Use the password you set for Gluons." : "We'll email you a code. If you're new, it creates your account.").foregroundStyle(Color.ink2)
        TextField("Email", text: $email, prompt: Text(verbatim: "you@business.com"))
            .textContentType(usesPassword ? .username : .emailAddress).autocorrectionDisabled().focused($focus, equals: .email)
            #if os(iOS)
            .keyboardType(.emailAddress).textInputAutocapitalization(.never)
            #endif
            .onSubmit { usesPassword ? focus = .password : send() }.accessibilityLabel("Email").accessibilityIdentifier("email")
        if usesPassword {
            SecureField("Password", text: $password).textContentType(.password).focused($focus, equals: .password).onSubmit(send).accessibilityLabel("Password").accessibilityIdentifier("password")
        }
        Button(usesPassword ? "Sign in" : "Email me a code", action: send).buttonStyle(.primaryWide).disabled(change.isBusy || !isReady).accessibilityIdentifier("continue")
        if PasskeyAvailability.isAvailable {
            Button { run { try await usePasskey() } } label: { Label("Use a passkey", systemImage: "person.badge.key") }.buttonStyle(.secondaryWide).disabled(change.isBusy)
        }
        Flow(endsAtEdge: usesPassword) {
            Button(usesPassword ? "Use an email code instead" : "Use a password instead") {
                usesPassword.toggle()
                change.error = nil
            }
            .accessibilityIdentifier("switch")
            if usesPassword { WebLink("Forgot it?", path: "/forgot-password") }
        }
        .buttonStyle(.borderless).font(.callout)
    }

    @ViewBuilder private func codeStep(_ challenge: String) -> some View {
        Text("We sent an 8-digit code to \(email). It expires in 10 minutes.").foregroundStyle(Color.ink2)
        TextField("Code", text: $code, prompt: Text("8-digit code")).accessibilityLabel("Code")
            .textContentType(.oneTimeCode).focused($focus, equals: .code).font(.title3.monospacedDigit())
            #if os(iOS)
            .keyboardType(.numberPad)
            #endif
            .onSubmit { verify(challenge) }.accessibilityIdentifier("code")
            .onChange(of: code) { _, typed in
                // A pasted code often brings a space or a line break with it.
                let digits = String(typed.filter(\.isNumber).prefix(8))
                if digits != typed { code = digits } else if digits.count == 8 { verify(challenge) }
            }
            .onAppear { focus = .code }
        Button("Sign in") { verify(challenge) }.buttonStyle(.primaryWide).disabled(change.isBusy || code.count != 8)
        Flow(endsAtEdge: true) {
            Button("Send a new code") { Task { await change.run("A new code is on its way. The last one no longer works.") { self.challenge = try await model.account.requestEmailCode(address); code = "" } } }
            Button("Use another email") { self.challenge = nil; code = ""; change.error = nil; change.notice = nil }
        }
        .buttonStyle(.borderless).font(.callout).disabled(change.isBusy)
    }

    private var address: String { email.trimmingCharacters(in: .whitespacesAndNewlines) }
    private var isReady: Bool { address.contains("@") && (!usesPassword || !password.isEmpty) }

    private func send() {
        guard isReady else { return }
        if usesPassword { return run { try await model.account.signIn(email: address, password: password) } }
        Task { await change.run { challenge = try await model.account.requestEmailCode(address) } }
    }

    private func verify(_ challenge: String) {
        guard code.count == 8 else { return }
        run { try await model.account.signIn(email: address, code: code, challenge: challenge) }
    }

    private func usePasskey() async throws {
        let challenge = try await model.account.passkeySignInChallenge()
        try await model.account.finishPasskeySignIn(try await PasskeyPrompt(window: window()).signIn(challenge, host: model.configuration.passkeyHost))
    }

    private func run(_ work: @escaping () async throws -> Void) {
        Task {
            await change.run { try await model.signIn(work) }
            password = ""
        }
    }
}

/// The card that every step before the app shares.
struct SignInPage<Content: View>: View {
    @ViewBuilder let content: Content

    var body: some View {
        // Centred while it fits, and scrolled when large text or a keyboard leaves less room.
        GeometryReader { room in
            ScrollView {
                VStack(alignment: .leading, spacing: 16) {
                    BrandMark()
                    content
                }
                .textFieldStyle(.roundedBorder).controlSize(.large)
                .frame(maxWidth: 420, alignment: .leading)
                .padding(24)
                .background(Color.surface, in: .rect(cornerRadius: 24))
                .padding(16)
                .frame(maxWidth: .infinity, minHeight: room.size.height)
            }
            .scrollBounceBehavior(.basedOnSize)
        }
        .background(Color.canvas)
    }
}

enum PasskeyAvailability {
    /// Apple ties a passkey to the website named in the app's signature, so a copy without a team can't show one.
    static var isAvailable: Bool { Build.isSignedByTeam }
}

extension EnvironmentValues {
    /// The window Apple's passkey sheet belongs to, asked for when it is needed.
    @Entry var passkeyWindow: @MainActor () -> PlatformWindow = {
        #if os(macOS)
        NSApplication.shared.keyWindow ?? NSApplication.shared.windows.first ?? NSWindow()
        #else
        let scenes = UIApplication.shared.connectedScenes.compactMap { $0 as? UIWindowScene }
        return (scenes.first { $0.activationState == .foregroundActive } ?? scenes.first)?.keyWindow ?? UIWindow()
        #endif
    }
}

#if os(macOS)
typealias PlatformWindow = NSWindow
#else
typealias PlatformWindow = UIWindow
#endif
