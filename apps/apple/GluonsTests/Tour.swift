import GluonsKit
import ImageIO
import SwiftUI
@testable import Gluons

/// How long something may take to appear before a test gives up. This is no measure of the app's speed: GitHub's computers
/// have stood still for 15 seconds at a time, and setting up one business took 80 on one of them.
nonisolated let patience = Duration.seconds(60)

/// Whether it came true in time. Asks again every moment, so a fast computer never waits. It asks on the main thread, because
/// what it asks about is on screen.
@MainActor func appears(within limit: Duration = patience, _ isDone: @MainActor () async throws -> Bool) async throws -> Bool {
    let end = ContinuousClock.now + limit
    while try await !isDone() {
        guard ContinuousClock.now < end else { return false }
        try await Task.sleep(for: .milliseconds(20))
    }
    return true
}

/// Walks the running app through every screen, with businesses that came out of the real workflow, and photographs its
/// own window. It needs no screen-recording permission and works on a Mac and in a simulator.
@MainActor
struct Tour {
    struct World: Decodable, Sendable {
        let email, password, organization: String
        let secondOrganization, automation, finishedRun, lostRun: String?
        let approvals: [String: String]?
    }

    struct Failure: Error, CustomStringConvertible { let description: String }

    let control: String
    let keep: (String, Data) throws -> Void
    private let app = Gluons.shared
    /// The page that should be on top, or nil for a section's own screen. Unset before the business opens.
    private var wanted: Route??
    private var last: Data?
    /// What VoiceOver couldn't explain, screen by screen.
    private(set) var unclear: [String] = []

    init(control: String, keep: @escaping (String, Data) throws -> Void) {
        self.control = control
        self.keep = keep
    }

    private mutating func show(_ place: Place, then route: Route? = nil) {
        app.router.show(place, then: route)
        wanted = .some(expected(place, route))
    }

    private func expected(_ place: Place, _ route: Route?) -> Route? { route ?? (app.router.isCompact ? place.onPhone?.page : nil) }

    /// A phone reports the pages of one stack in no fixed order, so there the stack itself says which is on top.
    private func isShown(_ route: Route?) -> Bool {
        #if os(iOS)
        if app.router.isCompact {
            func depth(_ controller: UIViewController?) -> Int? {
                if let tabs = controller as? UITabBarController { return depth(tabs.selectedViewController) }
                if let stack = controller as? UINavigationController { return stack.viewControllers.count }
                return controller?.children.lazy.compactMap { depth($0) }.first
            }
            let path = app.router.paths[app.router.place] ?? []
            // A page in a tab that was left before it finished opening never says it has gone, so only the open tab counts.
            return path.last == route && (route.map { Seen.routes.contains($0) } ?? true) && depth(window?.rootViewController) == path.count + 1
        }
        #endif
        return Seen.routes.last == route
    }

    static func seed<Value: Decodable>(_ control: String, _ path: String) async throws -> Value {
        guard let url = URL(string: control + path) else { throw Failure(description: "Bad control address") }
        var request = URLRequest(url: url)
        request.httpMethod = "POST"
        request.timeoutInterval = 240
        let (data, response) = try await URLSession.shared.data(for: request)
        guard (response as? HTTPURLResponse)?.statusCode == 200 else { throw Failure(description: String(decoding: data, as: UTF8.self)) }
        let decoder = JSONDecoder()
        decoder.keyDecodingStrategy = .convertFromSnakeCase
        return try decoder.decode(Value.self, from: data)
    }

    mutating func run() async throws {
        guard let model = app.model else { throw Failure(description: app.problem ?? "No server") }
        let world: World = try await Self.seed(control, "/world")
        try await until("the sign-in screen") { model.phase == .signedOut }
        try await picture("01-sign-in")
        try await shop(model)
        try await model.signIn { try await model.account.signIn(email: world.email, password: world.password) }
        if model.organization == nil {
            try await picture("02-businesses")
            try await model.open(business: world.organization)
        }
        try await until("the inbox") { app.inbox.hasRead }
        #if os(macOS)
        guard let list = sidebar(), list.count > 4_000 else { throw Failure(description: "The sidebar is blank") }
        try keep("09-sidebar", list)
        #endif
        for (at, place) in Place.allCases.enumerated() {
            show(place)
            try await picture(String(format: "%02d-%@", at + 10, place.rawValue))
        }
        for (name, id) in (world.approvals ?? [:]).sorted(by: { $0.key < $1.key }) {
            show(.approvals, then: .approval(id))
            try await picture("20-approval-\(name)")
        }
        show(.automations, then: world.automation.map(Route.automation))
        try await picture("30-automation")
        show(.automations, then: world.finishedRun.map(Route.run))
        try await picture("31-work-finished")
        show(.automations, then: world.lostRun.map(Route.run))
        try await picture("32-work-unclear")
        for (name, route) in [("security", Route.security), ("alerts", .alerts), ("data", .data)] {
            show(.you, then: route)
            try await picture("40-\(name)")
        }
        try await jump(among: world)
        look(dark: true)
        show(.live)
        try await picture("50-dark-live")
        if let id = world.approvals?["action"] { show(.approvals, then: .approval(id)) }
        try await picture("51-dark-approval")
        look(dark: false)
        #if canImport(UIKit)
        // Apple's check can't judge what larger text pushes off the screen, so someone looks at these.
        enlarge(true)
        show(.live)
        try await picture("52-large-live")
        if let id = world.approvals?["action"] { show(.approvals, then: .approval(id)) }
        try await picture("53-large-approval")
        show(.you)
        try await picture("54-large-you")
        enlarge(false)
        #endif
        try await model.business?.setEmergencyStop(true)
        await model.refresh()
        show(.live)
        try await picture("60-stopped")
        try require(visible: "stop-banner", inside: 40)
        try await model.business?.setEmergencyStop(false)
        await model.refresh()
        let reads = Seen.reads["Listing", default: 0]
        show(.approvals)
        try await until("the list") { Seen.reads["Listing", default: 0] > reads }
        Seen.isOffline = true
        model.changed()
        try await picture("61-offline")
        try require(visible: "stale-banner", inside: 40)
        show(.connections)
        try await picture("62-offline-first-read")
        Seen.isOffline = false
        await model.signOut()
        try await until("the sign-in screen again") { model.phase == .signedOut }
    }

    /// The labelled demo business: the shop someone built in a chat, with sales, posts with pictures and a price to settle.
    private mutating func shop(_ model: AppModel) async throws {
        try await model.signIn { try await model.account.demoSignIn() }
        try await until("the demo's inbox") { app.inbox.hasRead }
        guard let business = model.business, let plan = try await business.launchPlans().first(where: \.showsAStore) else { throw Failure(description: "The demo has no store") }
        show(.live)
        try await picture("03-shop-live")
        show(.feed)
        try await picture("04-shop-feed")
        show(.you)
        try await picture("05-shop-you")
        show(.live, then: .store(plan.id))
        try await picture("06-shop-store")
        look(dark: true)
        show(.live)
        try await picture("07-shop-live-dark")
        show(.feed)
        try await picture("08-shop-feed-dark")
        look(dark: false)
        await model.signOut()
        wanted = nil
        try await until("the sign-in screen after the demo") { model.phase == .signedOut }
    }

    /// The pictures for the App Store: the real app with the labelled practice business, in the order people decide things.
    mutating func store() async throws {
        guard let model = app.model else { throw Failure(description: app.problem ?? "No server") }
        let world: World = try await Self.seed(control, "/picture-world")
        #if os(macOS)
        window?.setFrame(NSRect(x: 40, y: 40, width: 1240, height: 780), display: true)
        lookActive()
        #endif
        try await until("the sign-in screen") { model.phase == .signedOut }
        try await model.signIn { try await model.account.signIn(email: world.email, password: world.password) }
        if model.organization == nil { try await model.open(business: world.organization) }
        try await until("the inbox") { app.inbox.hasRead }
        guard app.inbox.needsYou == 2 else { throw Failure(description: "Two orders wait, and the app counts \(app.inbox.needsYou)") }
        let stops: [(String, Place, Route?)] = [
            ("1-decide", .approvals, world.approvals?["action"].map(Route.approval)), ("2-live", .live, nil),
            ("3-read-the-order", .approvals, world.approvals?["review"].map(Route.approval)),
            ("4-confirmed", .automations, world.finishedRun.map(Route.run)), ("5-feed", .feed, nil)]
        for (name, place, route) in stops {
            show(place, then: route)
            try await until(name) { isShown(expected(place, route)) }
            try await Task.sleep(for: .milliseconds(1600))
            guard let data = storePicture() else { throw Failure(description: "\(name) could not be photographed") }
            try keep(name, data)
        }
        await model.signOut()
    }

    /// Links, alerts, Siri and the menu bar can ask for any screen from any other, faster than a person taps.
    private mutating func jump(among world: World) async throws {
        var stops: [(Place, Route?)] = Place.allCases.map { ($0, nil) }
        stops += (world.approvals ?? [:]).values.sorted().map { (.approvals, .approval($0)) }
        stops += [(.automations, world.automation.map(Route.automation)), (.automations, world.finishedRun.map(Route.run)), (.you, .security), (.you, .data)]
        for (place, route) in stops {
            for (next, page) in stops {
                show(place, then: route)
                try await Task.sleep(for: .milliseconds(5))
                show(next, then: page)
                try await until("\(next) \(page.map { "\($0)" } ?? "itself") after \(place) \(route.map { "\($0)" } ?? "itself"); it shows \(Seen.routes)") { isShown(expected(next, page)) }
            }
        }
    }

    func until(_ what: @autoclosure () -> String, _ isDone: @MainActor () -> Bool) async throws {
        guard try await appears(isDone) else { throw Failure(description: "Waited \(patience) for \(what())") }
    }

    #if os(macOS)
    private var window: NSWindow? { NSApplication.shared.windows.first { $0.identifier?.rawValue.contains("main") == true } ?? NSApplication.shared.windows.first { $0.isVisible && $0.canBecomeMain } }

    private func look(dark: Bool) { NSApplication.shared.appearance = dark ? NSAppearance(named: .darkAqua) : nil }

    private func sidebar() -> Data? {
        func table(in view: NSView?) -> NSView? { view.flatMap { view in view is NSTableView ? view : view.subviews.lazy.compactMap { table(in: $0) }.first } }
        guard let table = table(in: window?.contentView), let picture = table.bitmapImageRepForCachingDisplay(in: table.bounds) else { return nil }
        table.cacheDisplay(in: table.bounds, to: picture)
        return picture.representation(using: .png, properties: [:])
    }

    private func photograph() -> Data? {
        guard let view = window?.contentView?.superview ?? window?.contentView, let picture = view.bitmapImageRepForCachingDisplay(in: view.bounds) else { return nil }
        view.cacheDisplay(in: view.bounds, to: picture)
        return picture.representation(using: .png, properties: [:])
    }
    /// macOS draws a window grey unless its app is in front, and doesn't let a test come to the front. A store picture shows
    /// the app in use, so this test process answers yes when its own window asks.
    private func lookActive() {
        let yes: @convention(block) (AnyObject) -> Bool = { _ in true }
        for (type, names): (AnyClass, [String]) in [(NSWindow.self, ["isKeyWindow", "isMainWindow", "hasKeyAppearance", "hasMainAppearance", "_hasActiveAppearance"]), (NSApplication.self, ["isActive"])] {
            for name in names {
                if let method = class_getInstanceMethod(type, NSSelectorFromString(name)) { method_setImplementation(method, imp_implementationWithBlock(yes)) }
            }
        }
        window?.makeKeyAndOrderFront(nil)
        for name in [NSWindow.didBecomeKeyNotification, NSWindow.didBecomeMainNotification] { NotificationCenter.default.post(name: name, object: window) }
        NotificationCenter.default.post(name: NSApplication.didBecomeActiveNotification, object: NSApplication.shared)
    }

    /// Exactly what the screen shows of this window, on the plain 2880 by 1800 background that App Store Connect accepts.
    private func storePicture() -> Data? {
        // The system draws glass outside the app, so only the window server has the finished picture. An app may always ask
        // for its own window. Swift hides the call because ScreenCaptureKit replaced it for everything else.
        typealias Capture = @convention(c) (CGRect, UInt32, UInt32, UInt32) -> Unmanaged<CGImage>?
        guard let symbol = dlsym(UnsafeMutableRawPointer(bitPattern: -2), "CGWindowListCreateImage"), let window else { return nil }
        let onlyThisWindow: UInt32 = 1 << 3, withoutItsShadow: UInt32 = 1 << 0
        guard let image = unsafeBitCast(symbol, to: Capture.self)(.null, onlyThisWindow, UInt32(window.windowNumber), withoutItsShadow)?.takeRetainedValue(),
              let space = CGColorSpace(name: CGColorSpace.sRGB), let ground = Self.channels(of: Color.brand),
              let canvas = CGContext(data: nil, width: 2880, height: 1800, bitsPerComponent: 8, bytesPerRow: 0, space: space, bitmapInfo: CGImageAlphaInfo.noneSkipLast.rawValue)
        else { return nil }
        canvas.setFillColor(red: ground[0], green: ground[1], blue: ground[2], alpha: 1)
        canvas.fill(CGRect(x: 0, y: 0, width: 2880, height: 1800))
        let size = CGSize(width: window.frame.width * 2, height: window.frame.height * 2)
        canvas.interpolationQuality = .high
        canvas.setShadow(offset: CGSize(width: 0, height: -24), blur: 70, color: CGColor(gray: 0, alpha: 0.35))
        canvas.draw(image, in: CGRect(x: (2880 - size.width) / 2, y: (1800 - size.height) / 2, width: size.width, height: size.height))
        return canvas.makeImage().flatMap { NSBitmapImageRep(cgImage: $0).representation(using: .png, properties: [:]) }
    }
    #else
    private func storePicture() -> Data? {
        guard let window else { return nil }
        let format = UIGraphicsImageRendererFormat()
        // App Store Connect refuses a picture with transparency.
        format.opaque = true
        format.scale = window.traitCollection.displayScale
        return UIGraphicsImageRenderer(bounds: window.bounds, format: format).pngData { _ in window.drawHierarchy(in: window.bounds, afterScreenUpdates: true) }
    }

    private var window: UIWindow? { UIApplication.shared.connectedScenes.compactMap { ($0 as? UIWindowScene)?.keyWindow ?? ($0 as? UIWindowScene)?.windows.first }.first }

    private func look(dark: Bool) { window?.overrideUserInterfaceStyle = dark ? .dark : .unspecified }

    /// The largest text someone can choose in their settings.
    private func enlarge(_ isLarge: Bool) {
        if isLarge { window?.windowScene?.traitOverrides.preferredContentSizeCategory = .accessibilityExtraExtraExtraLarge } else { window?.windowScene?.traitOverrides.remove(UITraitPreferredContentSizeCategory.self) }
    }

    private func photograph() -> Data? {
        guard let window else { return nil }
        return UIGraphicsImageRenderer(bounds: window.bounds).pngData { _ in window.drawHierarchy(in: window.bounds, afterScreenUpdates: true) }
    }
    #endif

    /// Something can exist and still sit behind a title bar, so this looks for the message's own colour in the last picture.
    private func require(visible name: String, inside top: CGFloat) throws {
        guard let wanted = Self.channels(of: Color.attentionSoft) else { throw Failure(description: "No colour to compare for \(name)") }
        let frames = Seen.frames[name, default: []].filter { $0.height > 10 && $0.width > 200 && $0.minY >= top && $0.maxY < 360 }
        // The page's margin, where nothing else has this colour.
        let found = frames.compactMap { pixel(at: CGPoint(x: $0.minX + 4, y: $0.midY)) }
        guard found.contains(where: { zip(wanted, $0).allSatisfy { abs($0 - $1) < 0.05 } }) else { throw Failure(description: "\(name) can't be seen: \(frames) \(found)") }
    }

    private static func channels(of color: Color) -> [Double]? {
        let color = color.resolve(in: EnvironmentValues())
        return [color.red, color.green, color.blue].map(Double.init)
    }

    private func pixel(at point: CGPoint) -> [Double]? {
        guard let window, let last, let source = CGImageSourceCreateWithData(last as CFData, nil), let image = CGImageSourceCreateImageAtIndex(source, 0, nil), let space = CGColorSpace(name: CGColorSpace.sRGB) else { return nil }
        #if os(macOS)
        let width = window.frame.width
        #else
        let width = window.bounds.width
        #endif
        let scale = Double(image.width) / width
        guard let one = image.cropping(to: CGRect(x: point.x * scale, y: point.y * scale, width: 1, height: 1)) else { return nil }
        var bytes = [UInt8](repeating: 0, count: 4)
        guard let context = CGContext(data: &bytes, width: 1, height: 1, bitsPerComponent: 8, bytesPerRow: 4, space: space, bitmapInfo: CGImageAlphaInfo.premultipliedLast.rawValue) else { return nil }
        context.draw(one, in: CGRect(x: 0, y: 0, width: 1, height: 1))
        return bytes.prefix(3).map { Double($0) / 255 }
    }

    private mutating func picture(_ name: String) async throws {
        // A slow computer can take seconds to finish a jump, so the screen decides when it is there and not a clock.
        if let wanted {
            guard try await appears({ isShown(wanted) }) else { throw Failure(description: "\(name) should show \(String(describing: wanted)), and shows \(Seen.routes)") }
        }
        // Long enough for this screen's reads from a local server and its transition.
        try await Task.sleep(for: .milliseconds(1100))
        guard try await appears({ Seen.waiting.isEmpty }) else { throw Failure(description: "\(name) was still loading after \(patience)") }
        guard let data = photograph(), data.count > 8_000 else { throw Failure(description: "\(name) came out blank") }
        last = data
        try keep(name, data)
        #if os(macOS) && !targetEnvironment(macCatalyst)
        for problem in Hands().unclear() { unclear.append("\(name): \(problem)") }
        #endif
        if let wanted, !isShown(wanted) { throw Failure(description: "\(name) should show \(String(describing: wanted)), and shows \(Seen.routes)") }
    }
}
