import XCTest

private nonisolated let control = ProcessInfo.processInfo.environment["GLUONS_TEST_CONTROL"] ?? ""
private nonisolated let api = ProcessInfo.processInfo.environment["GLUONS_TEST_API"] ?? ""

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
        let row = element("place-\(title.lowercased())")
        let tab = app.tabBars.buttons[title]
        if tab.waitForExistence(timeout: 3) { tap(tab, title) } else { tap(row, title) }
    }

    /// The way an owner gets there: from what waits on Live.
    func openWhatWaits() {
        open("Live")
        tap(element("needs-you"), "what needs you")
    }

    /// Apple's own check. It also reports a layout group that belongs to the system's split view and has no name to give; those
    /// aren't controls and hold no words of their own.
    func audit() throws {
        try app.performAccessibilityAudit { issue in
            guard issue.auditType == .sufficientElementDescription, let element = issue.element else { return false }
            return [.group, .splitGroup, .other, .scrollView, .window].contains(element.elementType) && element.identifier.isEmpty && element.label.isEmpty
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
        for title in ["Live", "Feed", "You"] {
            owner.open(title)
            try await Task.sleep(for: .seconds(2))
            try owner.audit()
        }
        owner.openWhatWaits()
        try await Task.sleep(for: .seconds(2))
        try owner.audit()
        owner.tap(owner.element("approval-\(try XCTUnwrap(world.approvals?["action"]))"), "the request")
        XCTAssertTrue(owner.element("approve").waitForExistence(timeout: 15))
        try owner.audit()
    }

    /// The shop someone built in a chat: this week's sales, the store itself, and a price settled from a post.
    @MainActor func testAnOwnerSettlesAPriceFromAPostAndSeesItInTheStore() async throws {
        let owner = Owner()
        owner.app.launchEnvironment["GLUONS_TEST_API"] = api
        owner.app.launch()
        owner.tap(owner.element("demo"), "the demo business")
        XCTAssertTrue(owner.element("store").waitForExistence(timeout: 30), "Live never showed the store")
        try owner.audit()
        owner.open("Feed")
        let raise = owner.element("choice-raise_price")
        if raise.waitForExistence(timeout: 10) { owner.tap(raise, "Raise the price") }
        XCTAssertTrue(owner.element("outcome").waitForExistence(timeout: 15), "the post never said what was decided")
        try owner.audit()
        owner.open("Live")
        owner.tap(owner.element("store"), "the store")
        XCTAssertTrue(owner.app.staticTexts["Your price"].waitForExistence(timeout: 15), "the store never showed the owner's price")
        try owner.audit()
    }
}
