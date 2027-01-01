#if os(macOS)
import AppKit
import Foundation
import GluonsKit
import Testing
@testable import Gluons

/// Presses the Mac app's own buttons and types in its fields, then asks the server what really happened. It works from inside
/// the app, so it needs no permission to control the computer. GluonsUITests does the same from outside, on an iPhone too.
@MainActor
struct Hands {
    struct Lost: Error, CustomStringConvertible { let description: String }

    /// SwiftUI names its controls only once an assistive tool asks, and this asks the way one does.
    init() {
        let app = NSApplication.shared as NSObject, set = NSSelectorFromString("accessibilitySetValue:forAttribute:")
        if app.responds(to: set) { app.perform(set, with: NSNumber(value: true), with: "AXEnhancedUserInterface") }
    }

    private func read<Value>(_ key: String, of element: NSObject, as type: Value.Type = Value.self) -> Value? {
        element.responds(to: NSSelectorFromString(key)) ? element.value(forKey: key) as? Value : nil
    }

    private func all(in element: NSObject, depth: Int = 0) -> [NSObject] {
        guard depth < 60 else { return [] }
        let children = (read("accessibilityChildren", of: element) ?? [Any]()).compactMap { $0 as? NSObject }
        return [element] + children.flatMap { all(in: $0, depth: depth + 1) }
    }

    /// Sheets come last, so a question on top is found by its own buttons.
    private var elements: [NSObject] { NSApplication.shared.windows.filter(\.isVisible).flatMap { all(in: $0) } }

    private func names(of element: NSObject) -> [String] {
        ["accessibilityIdentifier", "accessibilityTitle", "accessibilityLabel"].compactMap { read($0, of: element) }.filter { !$0.isEmpty }
    }

    func sees(_ name: String) -> Bool { elements.contains { names(of: $0).contains(name) } }

    /// Every word on screen, for a failure that has to explain itself.
    func words() -> [String] { Array(Set(elements.flatMap(names))).sorted() }

    /// Whether an assistive tool is offered a press. A menu opened from here would hold the test until someone closed it.
    func canPress(_ name: String) -> Bool {
        elements.contains { names(of: $0).contains(name) && (read("accessibilityActionNames", of: $0, as: [String].self) ?? []).contains("AXPress") }
    }

    /// What someone who can't see the screen would be stuck on: a control with no name or no press, or words with no role.
    /// Also what a test would be stuck on: several buttons under one name.
    func unclear() -> [String] {
        let controls = ["AXButton", "AXPopUpButton", "AXMenuButton", "AXCheckBox", "AXRadioButton", "AXDisclosureTriangle", "AXTextField", "AXTextArea", "AXSlider", "AXLink"]
        // A name given to a whole card replaces the name of every button in it, and then nothing can find them.
        var named: [String: Set<String>] = [:]
        for element in elements where ["AXButton", "AXPopUpButton", "AXMenuButton"].contains(read("accessibilityRole", of: element, as: String.self) ?? "") {
            guard let identifier = read("accessibilityIdentifier", of: element, as: String.self), !identifier.isEmpty, !identifier.hasPrefix("_"),
                  NSImage(systemSymbolName: identifier, accessibilityDescription: nil) == nil else { continue } // the system names a button after its symbol
            named[identifier, default: []].formUnion(["accessibilityTitle", "accessibilityLabel"].compactMap { read($0, of: element, as: String.self) }.filter { !$0.isEmpty })
        }
        let shared = named.filter { $0.value.count > 1 }.map { "one name for several: '\($0.key)' \($0.value.sorted())" }.sorted()
        return shared + elements.compactMap { element in
            let role = read("accessibilityRole", of: element, as: String.self) ?? "", size = read("accessibilityFrame", of: element, as: NSRect.self)?.size ?? .zero
            guard size.width > 1, size.height > 1, !["_NSTheme", "NSAccessibilityScroller"].contains(where: String(describing: Swift.type(of: element)).hasPrefix) else { return nil }
            let identifier = read("accessibilityIdentifier", of: element, as: String.self) ?? ""
            let spoken = ["accessibilityTitle", "accessibilityLabel"].compactMap { read($0, of: element, as: String.self) }.filter { !$0.isEmpty }
            let labelled = (read("accessibilityTitleUIElement", of: element, as: NSObject.self)).map { !names(of: $0).isEmpty || read("accessibilityValue", of: $0, as: String.self) != nil } ?? false
            if role == "AXUnknown" || role.isEmpty, !spoken.isEmpty { return "no role: \(spoken) \(identifier)" }
            if controls.contains(role), spoken.isEmpty, !labelled { return "no name: \(role) '\(identifier)' \(size) \(Swift.type(of: element))" }
            if role == "AXDisclosureTriangle", !(read("accessibilityActionNames", of: element, as: [String].self) ?? []).contains("AXPress") { return "no press: \(role) \(spoken) \(identifier)" }
            return nil
        }
    }

    func press(_ name: String) async throws {
        let selector = NSSelectorFromString("accessibilityPerformPress")
        for _ in 0..<200 {
            if let element = elements.last(where: { names(of: $0).contains(name) && $0.responds(to: selector) && (read("isAccessibilityEnabled", of: $0) ?? true) && read("accessibilityRole", of: $0, as: String.self) != "AXGroup" }) {
                element.perform(selector)
                return try await Task.sleep(for: .milliseconds(150))
            }
            try await Task.sleep(for: .milliseconds(50))
        }
        throw Lost(description: "Nothing to press called \(name). On screen: \(words())")
    }

    private func views<Kind: NSView>(_ kind: Kind.Type) -> [Kind] {
        func below(_ view: NSView) -> [Kind] { (view as? Kind).map { [$0] } ?? view.subviews.flatMap(below) }
        return NSApplication.shared.windows.filter(\.isVisible).compactMap(\.contentView).flatMap(below)
    }

    func type(_ text: String, into isField: (NSTextField) -> Bool) async throws {
        for _ in 0..<100 {
            if let field = views(NSTextField.self).first(where: { $0.isEditable && isField($0) }), let window = field.window, window.makeFirstResponder(field), let editor = field.currentEditor() as? NSTextView {
                editor.selectAll(nil)
                editor.insertText(text, replacementRange: editor.selectedRange())
                return try await Task.sleep(for: .milliseconds(100))
            }
            try await Task.sleep(for: .milliseconds(50))
        }
        throw Lost(description: "No field to type in. On screen: \(words())")
    }

    func choose(_ title: String, afterChoosing isMenu: (NSPopUpButton) -> Bool) async throws {
        guard let menu = views(NSPopUpButton.self).first(where: isMenu), let at = menu.itemTitles.firstIndex(where: { $0.contains(title) }) else {
            throw Lost(description: "No menu offers \(title): \(views(NSPopUpButton.self).map(\.itemTitles))")
        }
        menu.menu?.performActionForItem(at: at)
        try await Task.sleep(for: .milliseconds(200))
    }

    func until(_ what: String, _ isDone: () async throws -> Bool) async throws {
        for _ in 0..<150 {
            if try await isDone() { return }
            try await Task.sleep(for: .milliseconds(100))
        }
        throw Lost(description: "Waited 15 seconds for \(what). On screen: \(words())")
    }
}

extension AppTests {
    private struct Orders: Decodable { let count: Int }

    private func orders() async throws -> Int {
        let (data, _) = try await URLSession.shared.data(from: try #require(URL(string: "\(control)/erp-orders")))
        return try JSONDecoder().decode(Orders.self, from: data).count
    }

    @Test(.enabled(if: !control.isEmpty, "Start scripts/test_server.py and set GLUONS_TEST_API and GLUONS_TEST_CONTROL"), .timeLimit(.minutes(3)))
    func everyDecisionPressedInTheAppReachesTheServer() async throws {
        let app = Gluons.shared, hands = Hands(), model = try #require(app.model)
        let world: Tour.World = try await Tour.seed(control, "/world")
        try await hands.until("the sign-in screen") { model.phase == .signedOut }

        // A wrong password first: the app says so and stays where it is.
        try await hands.press("switch")
        try await hands.type(world.email) { !($0 is NSSecureTextField) }
        try await hands.type("not the password") { $0 is NSSecureTextField }
        try await hands.press("continue")
        try await hands.until("a refusal in words") { hands.sees("problem") }
        #expect(model.phase == .signedOut)
        try await hands.type(world.password) { $0 is NSSecureTextField }
        try await hands.press("continue")
        try await hands.press("business-Harbor Foods")
        try await hands.until("the business") { app.inbox.hasRead }
        let business = try #require(model.business)
        #expect(model.organization?.id == world.organization)
        try await hands.until("the business menu") { hands.sees("Business: Harbor Foods") }
        #expect(hands.canPress("Business: Harbor Foods") && !hands.canPress("Live"), "a menu can be opened without a mouse, and a word can't be pressed")

        // Approve: nothing is written until the question is answered, and then exactly one order is.
        let before = try await orders()
        let action = try #require(world.approvals?["action"])
        app.router.show(.approvals)
        try await hands.press("approval-\(action)")
        try await hands.press("approve")
        try await hands.until("the question") { hands.sees("Cancel") }
        #expect(try await business.approval(action).status == "pending", "the first press only asks")
        try await hands.press("Approve $209.00")
        try await hands.until("the approval on the server") { try await business.approval(action).status == "approved" }
        let _: [String: Int] = try await Tour.seed(control, "/drain")
        #expect(try await orders() == before + 1)

        // Deny, with a note: the record keeps the note and nothing is written.
        let other = try #require(try await business.approvals(.pending).first { $0.kind != "review" })
        app.router.show(.approvals, then: .approval(other.id))
        try await hands.until("the other request") { Seen.routes.last == .approval(other.id) && hands.sees("deny") }
        try await hands.type("Wrong customer") { $0.placeholderString?.hasPrefix("Optional") == true }
        try await hands.press("deny")
        try await hands.until("the question") { hands.sees("Cancel") }
        try await hands.press("Deny")
        try await hands.until("the refusal on the server") { try await business.approval(other.id).status == "denied" }
        #expect(try await business.approval(other.id).decisions?.first?.reason == "Wrong customer")
        let _: [String: Int] = try await Tour.seed(control, "/drain")
        #expect(try await orders() == before + 1)

        // Correct an order: it can't be sent until every line has a product, and then it comes back for approval.
        let review = try #require(world.approvals?["review"])
        app.router.show(.approvals, then: .approval(review))
        try await hands.until("the order") { Seen.routes.last == .approval(review) && hands.sees("use-corrections") }
        try await hands.choose("Olive", afterChoosing: { $0.titleOfSelectedItem == "Choose a product" })
        try await hands.press("use-corrections")
        try await hands.until("the correction on the server") { try await business.approval(review).status == "approved" }
        let _: [String: Int] = try await Tour.seed(control, "/drain")
        let next = try await business.approvals(.pending)
        #expect(next.contains { $0.kind != "review" && $0.id != other.id }, "the finished order waits for approval")
        #expect(try await orders() == before + 1)

        // The emergency stop, on and off.
        app.router.show(.live)
        try await hands.until("the Live screen") { Seen.routes.isEmpty && hands.sees("needs-you") }
        try await Task.sleep(for: .milliseconds(500))
        try await hands.press("emergency-stop")
        try await hands.press("Turn on emergency stop")
        try await hands.until("the stop") { model.organization?.isStopped == true }
        #expect(try await model.account.currentBusiness().isStopped)
        try await hands.press("Release stop")
        try await hands.until("the question") { hands.sees("Cancel") }
        try await hands.press("Release stop")
        try await hands.until("the release") { model.organization?.isStopped == false }

        app.router.show(.you)
        try await hands.press("sign-out")
        try await hands.until("the sign-in screen again") { model.phase == .signedOut }
        await #expect(throws: APIError.self, "the server ended the sign-in too") { try await model.account.session() }
    }
}
#endif
