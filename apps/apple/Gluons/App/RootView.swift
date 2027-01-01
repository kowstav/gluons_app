import GluonsKit
import SwiftUI

struct RootView: View {
    private let app = Gluons.shared

    var body: some View {
        if let model = app.model {
            SignedInOrOut()
                .environment(model).environment(app.router).environment(app.inbox).environment(app.lock).environment(app.alerts)
                .tint(.action)
        } else {
            ContentUnavailableView("Gluons can't start", systemImage: "wrench.and.screwdriver", description: Text(app.problem ?? ""))
        }
    }
}

private struct SignedInOrOut: View {
    @Environment(AppModel.self) private var model
    @Environment(AppLock.self) private var lock
    @Environment(\.scenePhase) private var scenePhase
    @Environment(\.accessibilityReduceMotion) private var reduceMotion

    var body: some View {
        Group {
            #if os(macOS)
            // A sheet would stay usable above a cover, so the Mac takes the whole screen away while locked.
            if lock.isLocked { LockView() } else { screen }
            #else
            screen.background { LockWindow(isLocked: lock.isLocked, isHidden: lock.isOn && scenePhase != .active) }
            #endif
        }
        .animation(reduceMotion ? nil : .smooth(duration: 0.25), value: model.phase)
        .task { if model.phase == .starting { await model.refresh() } }
        .onChange(of: scenePhase) { _, phase in
            switch phase {
            case .active: Task {
                await lock.unlock()
                if model.session != nil { await model.refresh() }
            }
            case .background: lock.lock()
            default: break
            }
        }
        .onOpenURL { model.open(url: $0) }
        .onContinueUserActivity(NSUserActivityTypeBrowsingWeb) { if let url = $0.webpageURL { model.open(url: url) } }
    }

    @ViewBuilder private var screen: some View {
        switch model.phase {
        case .starting: ProgressView().controlSize(.large).frame(maxWidth: .infinity, maxHeight: .infinity).background(Color.canvas).accessibilityLabel("Opening Gluons")
        case .unreachable(let message):
            ContentUnavailableView {
                Label("Can't reach Gluons", systemImage: "wifi.exclamationmark")
            } description: {
                Text(message + " You're still signed in.")
            } actions: {
                Button("Try again") { Task { await model.refresh() } }.buttonStyle(.primary)
                Button("Sign out") { Task { await model.signOut() } }.buttonStyle(.secondary)
            }
        case .signedOut: SignInView()
        case .needsCode: SecondStepView()
        case .chooseBusiness: BusinessPickerView()
        case .needsSecondFactor(let business): ProtectView(business: business)
        case .ready(let organization): MainView(organization: organization).id(organization.id)
        }
    }
}

struct LockView: View {
    @Environment(AppLock.self) private var lock
    @Environment(AppModel.self) private var model

    var body: some View {
        VStack(spacing: 18) {
            BrandMark(size: 72)
            Text("Gluons is locked").font(.title2.weight(.semibold))
            if let problem = lock.problem { Text(problem).font(.callout).foregroundStyle(Color.danger).multilineTextAlignment(.center) }
            Button("Unlock with \(AppLock.method ?? "your passcode")") { Task { await lock.unlock() } }.buttonStyle(.primary)
            Button("Sign out") { Task { await model.signOut() } }.buttonStyle(.borderless)
        }
        .padding(24).frame(maxWidth: .infinity, maxHeight: .infinity).background(Color.canvas)
        .task { await lock.unlock() }
    }
}

#if !os(macOS)
/// Covers everything, sheets included, in a window of its own. What someone was typing is still there after unlocking.
private struct LockWindow: UIViewRepresentable {
    @Environment(AppLock.self) private var lock
    @Environment(AppModel.self) private var model
    let isLocked: Bool
    let isHidden: Bool

    final class Anchor: UIView {
        var cover: UIWindow?
        var update: (() -> Void)?
        override func didMoveToWindow() { super.didMoveToWindow(); update?() }
    }

    func makeUIView(context: Context) -> Anchor { Anchor() }

    func updateUIView(_ anchor: Anchor, context: Context) {
        let show = {
            guard let scene = anchor.window?.windowScene else { return }
            guard isLocked || isHidden else {
                anchor.cover?.isHidden = true
                return anchor.cover = nil
            }
            let window = anchor.cover ?? UIWindow(windowScene: scene)
            window.windowLevel = .alert + 1
            let page = isLocked ? AnyView(LockView().environment(lock).environment(model).tint(.action))
                : AnyView(BrandMark(size: 72).frame(maxWidth: .infinity, maxHeight: .infinity).background(Color.canvas))
            if let host = window.rootViewController as? UIHostingController<AnyView> { host.rootView = page } else { window.rootViewController = UIHostingController(rootView: page) }
            window.isHidden = false
            anchor.cover = window
        }
        anchor.update = show
        show()
    }

    static func dismantleUIView(_ anchor: Anchor, coordinator: ()) {
        anchor.cover?.isHidden = true
        anchor.cover = nil
    }
}
#endif
