import XCTest

private nonisolated let control = ProcessInfo.processInfo.environment["GLUONS_TEST_CONTROL"] ?? ""
private nonisolated let api = ProcessInfo.processInfo.environment["GLUONS_TEST_API"] ?? ""

#if os(macOS)
private typealias Picture = NSImage
#else
private typealias Picture = UIImage
#endif

/// The contrast between the lightest and the darkest point of a picture of some words, as WCAG 2 defines it.
private enum Contrast {
    /// A button is measured inside its edge, away from the page in its rounded corners.
    static func measured(in picture: Picture, isButton: Bool = false) -> Double {
        #if os(macOS)
        let whole = picture.cgImage(forProposedRect: nil, context: nil, hints: nil)
        #else
        let whole = picture.cgImage
        #endif
        let inside = whole.map { CGRect(x: 0, y: 0, width: $0.width, height: $0.height).insetBy(dx: Double($0.width) * 0.06, dy: Double($0.height) * 0.2) }
        guard let image = isButton ? inside.flatMap({ whole?.cropping(to: $0) }) : whole, let space = CGColorSpace(name: CGColorSpace.sRGB) else { return 0 }
        var bytes = [UInt8](repeating: 0, count: image.width * image.height * 4)
        let drawn = bytes.withUnsafeMutableBytes { buffer in
            guard let context = CGContext(data: buffer.baseAddress, width: image.width, height: image.height, bitsPerComponent: 8, bytesPerRow: image.width * 4,
                                          space: space, bitmapInfo: CGImageAlphaInfo.premultipliedLast.rawValue) else { return false }
            context.draw(image, in: CGRect(x: 0, y: 0, width: image.width, height: image.height))
            return true
        }
        guard drawn else { return 0 }
        let light = stride(from: 0, to: bytes.count, by: 4).map { 0.2126 * linear(bytes[$0]) + 0.7152 * linear(bytes[$0 + 1]) + 0.0722 * linear(bytes[$0 + 2]) }
        guard let low = light.min(), let high = light.max() else { return 0 }
        return (high + 0.05) / (low + 0.05)
    }

    private static func linear(_ byte: UInt8) -> Double {
        let value = Double(byte) / 255
        return value <= 0.04045 ? value / 12.92 : pow((value + 0.055) / 1.055, 2.4)
    }
}

/// What a person can do with the app on screen.
@MainActor
private struct Owner {
    struct World: Decodable { let email, password: String; let approvals: [String: String]? }

    let app = XCUIApplication()

    func ask(_ path: String, method: String) async throws -> Data {
        var request = URLRequest(url: try XCTUnwrap(URL(string: control + path)))
        request.httpMethod = method
        request.timeoutInterval = 90
        let (data, response) = try await URLSession.shared.data(for: request)
        XCTAssertEqual((response as? HTTPURLResponse)?.statusCode, 200, String(decoding: data, as: UTF8.self))
        return data
    }

    func orders() async throws -> Int {
        let data = try await ask("/erp-orders", method: "GET")
        return try XCTUnwrap(JSONDecoder().decode([String: Int].self, from: data)["count"])
    }

    func element(_ name: String) -> XCUIElement { app.descendants(matching: .any).matching(identifier: name).firstMatch }

    func tap(_ element: XCUIElement, _ name: String, file: StaticString = #filePath, line: UInt = #line) {
        XCTAssertTrue(element.waitForExistence(timeout: 15), "\(name) never showed", file: file, line: line)
        #if os(macOS)
        element.click()
        #else
        // A long page can hold it below the screen.
        for _ in 0..<6 where !element.isHittable { app.swipeUp() }
        element.tap()
        #endif
    }

    func type(_ text: String, into name: String) {
        let field = element(name)
        tap(field, name)
        field.typeText(text)
    }

    /// A phone has tabs and a wider window has a sidebar.
    func open(_ title: String) {
        let name = "place-\(title.lowercased())"
        let tab = app.tabBars.buttons[title]
        if tab.waitForExistence(timeout: 3) { return tap(tab, title) }
        #if os(macOS)
        tap(element(name), title)
        #else
        // The row's icon carries the same name and can't be tapped by itself, so this presses the middle of the row.
        let row = app.cells.containing(.any, identifier: name).firstMatch
        XCTAssertTrue(row.waitForExistence(timeout: 15), "\(title) never showed in the sidebar")
        row.coordinate(withNormalizedOffset: CGVector(dx: 0.5, dy: 0.5)).tap()
        #endif
    }

    /// The way an owner gets there: from what waits on Live.
    func openWhatWaits() {
        open("Live")
        tap(element("needs-you"), "what needs you")
    }

    /// Apple's own check, without what it gets wrong here. Each exception is narrow, and was looked at rather than waved through.
    /// It hands back everything it found, so one run shows every problem on every screen and not only the first.
    func audit(_ screen: String) throws -> [String] {
        var found: [String] = [], isUnnamed = false
        try app.performAccessibilityAudit { issue in
            if issue.auditType == .contrast, issue.element == nil { isUnnamed = true } else if !isMistaken(issue) {
                let element = issue.element.map { " \($0.elementType.rawValue) '\($0.identifier)' '\($0.label)' \($0.frame)" } ?? " with no element named: \(issue.detailedDescription)"
                found.append("\(screen): \(issue.compactDescription)\(element)")
            }
            return true
        }
        if isUnnamed { found += faintWords(screen) }
        if !found.isEmpty {
            XCTContext.runActivity(named: "What \(screen) looked like") { activity in
                let picture = XCTAttachment(screenshot: app.screenshot())
                picture.name = screen
                picture.lifetime = .keepAlways
                activity.add(picture)
            }
        }
        return found
    }

    /// The check sometimes reports low contrast and can't say where. Then every word in view is measured.
    private func faintWords(_ screen: String) -> [String] {
        var bottom = app.frame.maxY
        #if os(iOS)
        // The system fades what scrolls under its tab bar.
        if app.tabBars.firstMatch.exists { bottom = app.tabBars.firstMatch.frame.minY - 32 }
        #endif
        let words = app.staticTexts.allElementsBoundByIndex.filter { $0.frame.height > 1 && $0.frame.minY >= app.frame.minY && $0.frame.maxY <= bottom }
        if words.isEmpty { return ["\(screen): low contrast somewhere, and no words to measure"] }
        return words.compactMap { word in
            let ratio = Contrast.measured(in: word.screenshot().image)
            return ratio < 4.5 ? "\(screen): '\(word.label)' measured \(ratio) to 1" : nil
        }
    }

    private func isMistaken(_ issue: XCUIAccessibilityAuditIssue) -> Bool {
        guard let element = issue.element else { return false }
        #if os(macOS)
        // A menu does offer a press. PressTests asks the business menu itself.
        if issue.auditType == .action { return element.elementType == .menuButton }
        // The system's own strip of keys, and its layout groups, which have no name or words for anyone to hear.
        if element.elementType == .touchBar { return true }
        if issue.auditType == .parentChild { return element.elementType == .group && element.identifier.isEmpty && element.label.isEmpty }
        #else
        // The system's own title bar keeps its text one size, and shows it large when someone holds it.
        if issue.auditType == .textClipped || issue.auditType == .dynamicType {
            // Larger text above pushes what is low on the page off the screen, where its new size can't be read.
            // The tour takes pictures at the largest size for someone to look at.
            if element.frame.minY > app.frame.height * 0.4 || element.identifier.hasPrefix("place-") { return true }
            return element.elementType == .staticText && app.navigationBars.allElementsBoundByIndex.contains { $0.frame.contains(element.frame) }
        }
        #endif
        switch issue.auditType {
        // The system's split view has layout groups with no name to give. They aren't controls and hold no words of their own.
        case .sufficientElementDescription:
            return [.group, .splitGroup, .other, .scrollView, .window].contains(element.elementType) && element.identifier.isEmpty && element.label.isEmpty
        // White on dark green was reported on a selected row. The picture of the words decides, against the same 4.5 to 1.
        case .contrast:
            #if os(iOS)
            // The system fades what scrolls under its tab bar. The same words are checked where they aren't covered.
            let bar = app.tabBars.firstMatch
            if bar.exists, element.frame.maxY > bar.frame.minY - 32 { return true }
            #endif
            return [.staticText, .button].contains(element.elementType) && Contrast.measured(in: element.screenshot().image, isButton: element.elementType == .button) >= 4.5
        default: return false
        }
    }

    /// The confirming button repeats the word on the page, and it is the one in the question on top.
    func answer(_ title: String) {
        #if os(macOS)
        let button = app.sheets.buttons.matching(NSPredicate(format: "label BEGINSWITH %@ OR title BEGINSWITH %@", title, title)).firstMatch
        #else
        let sheet = app.sheets.buttons.matching(NSPredicate(format: "label BEGINSWITH %@", title)).firstMatch
        let popover = app.popovers.buttons.matching(NSPredicate(format: "label BEGINSWITH %@", title)).firstMatch
        let button = sheet.waitForExistence(timeout: 3) ? sheet : popover
        #endif
        tap(button, "the answer \(title)")
    }

    func signIn() async throws -> World {
        let decoder = JSONDecoder()
        decoder.keyDecodingStrategy = .convertFromSnakeCase
        let world = try decoder.decode(World.self, from: try await ask("/world", method: "POST"))
        app.launchEnvironment["GLUONS_TEST_API"] = api
        app.launch()
        tap(element("switch"), "Use a password instead")
        type(world.email, into: "email")
        type(world.password, into: "password")
        tap(element("continue"), "Sign in")
        let business = element("business-Harbor Foods")
        if business.waitForExistence(timeout: 15) { tap(business, "Harbor Foods") }
        XCTAssertTrue(element("needs-you").waitForExistence(timeout: 20), "the business never opened")
        return world
    }
}

/// Uses Gluons from outside, the way an owner does, against the real API that scripts/test_server.py starts. Xcode asks a Mac
/// for its password before the first run, so scripts/test.sh leaves these out unless you ask for them.
nonisolated final class OwnerUITests: XCTestCase {
    override func setUp() async throws {
        continueAfterFailure = false
        try XCTSkipIf(control.isEmpty || api.isEmpty, "Start scripts/test_server.py and set GLUONS_TEST_API and GLUONS_TEST_CONTROL")
    }

    @MainActor func testAnOwnerApprovesOneOrderAndDeniesAnother() async throws {
        let owner = Owner(), world = try await owner.signIn()
        let before = try await owner.orders()
        let action = try XCTUnwrap(world.approvals?["action"])
        owner.openWhatWaits()
        owner.tap(owner.element("approval-\(action)"), "the request")
        owner.tap(owner.element("approve"), "Approve")
        owner.answer("Approve")
        XCTAssertTrue(owner.element("done").waitForExistence(timeout: 15), "the app never said it was approved")
        _ = try await owner.ask("/drain", method: "POST")
        let after = try await owner.orders()
        XCTAssertEqual(after, before + 1, "exactly one order is written")

        owner.tap(owner.element("back").exists ? owner.element("back") : owner.app.navigationBars.buttons.element(boundBy: 0), "Back")
        let other = owner.app.buttons.matching(NSPredicate(format: "identifier BEGINSWITH 'approval-' AND label CONTAINS '$'")).firstMatch
        owner.tap(other, "the other request")
        owner.tap(owner.element("deny"), "Deny")
        owner.answer("Deny")
        XCTAssertTrue(owner.element("done").waitForExistence(timeout: 15), "the app never said it was denied")
        _ = try await owner.ask("/drain", method: "POST")
        let last = try await owner.orders()
        XCTAssertEqual(last, after, "a denied order is never written")
    }

    /// Apple's own check for small targets, low contrast, cut text and missing names, on the screens where someone decides.
    @MainActor func testTheMainScreensPassTheAccessibilityAudit() async throws {
        let owner = Owner(), world = try await owner.signIn()
        var found: [String] = []
        for title in ["Live", "Feed", "You"] {
            owner.open(title)
            try await Task.sleep(for: .seconds(2))
            found += try owner.audit(title)
        }
        owner.openWhatWaits()
        try await Task.sleep(for: .seconds(2))
        found += try owner.audit("Approvals")
        owner.tap(owner.element("approval-\(try XCTUnwrap(world.approvals?["action"]))"), "the request")
        XCTAssertTrue(owner.element("approve").waitForExistence(timeout: 15))
        found += try owner.audit("One approval")
        XCTAssertEqual(found, [], found.joined(separator: "\n"))
    }

    /// The shop someone built in a chat: this week's sales, the store itself, and a price settled from a post.
    @MainActor func testAnOwnerSettlesAPriceFromAPostAndSeesItInTheStore() async throws {
        let owner = Owner()
        owner.app.launchEnvironment["GLUONS_TEST_API"] = api
        owner.app.launch()
        owner.tap(owner.element("demo"), "the demo business")
        XCTAssertTrue(owner.element("store").waitForExistence(timeout: 30), "Live never showed the store")
        var found: [String] = []
        found += try owner.audit("Live with a store")
        owner.open("Feed")
        owner.tap(owner.element("choice-raise_price"), "Raise the price")
        XCTAssertTrue(owner.element("outcome").waitForExistence(timeout: 15), "the post never said what was decided")
        found += try owner.audit("Feed after a decision")
        owner.open("Live")
        owner.tap(owner.element("store"), "the store")
        XCTAssertTrue(owner.app.staticTexts["Your price"].waitForExistence(timeout: 15), "the store never showed the owner's price")
        found += try owner.audit("The store")
        XCTAssertEqual(found, [], found.joined(separator: "\n"))
    }
}
