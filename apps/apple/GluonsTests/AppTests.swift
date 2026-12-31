import Foundation
import SwiftUI
import GluonsKit
import Testing
@testable import Gluons

nonisolated let control = ProcessInfo.processInfo.environment["GLUONS_TEST_CONTROL"] ?? ""

/// These run inside the real app, one at a time, because there is one of it.
@MainActor @Suite(.serialized)
struct AppTests {
    @Test(.enabled(if: !control.isEmpty, "Start scripts/test_server.py and set GLUONS_TEST_API and GLUONS_TEST_CONTROL"), .timeLimit(.minutes(3)))
    func everyScreenShowsRealWork() async throws {
        var names: [String] = []
        var tour = Tour(control: control) { name, data in
            names.append(name)
            Attachment.record(data, named: "\(name).png")
        }
        try await tour.run()
        #expect(names.count >= 20)
    }

    @Test(.enabled(if: ProcessInfo.processInfo.environment["GLUONS_STORE_PICTURES"] != nil, "scripts/test.sh --pictures takes these"), .timeLimit(.minutes(3)))
    func picturesForTheStore() async throws {
        var tour = Tour(control: control) { name, data in Attachment.record(data, named: "\(name).png") }
        try await tour.store()
    }

    @Test func aLinkOpensTheRightScreenOnAPhoneAndOnAWideScreen() {
        let router = Router()
        router.fit(compact: true)
        #expect(router.go(to: .approvals(id: "apr_1")) == nil)
        #expect(router.place == .approvals && router.paths[.approvals] == [.approval("apr_1")])
        // A phone has no Problems tab, so it opens under You.
        #expect(router.go(to: .problems(id: "inc_1")) == nil)
        #expect(router.place == .you && router.paths[.you] == [.problems] && router.problem == "inc_1")
        #expect(router.go(to: .run(id: "run_1")) == nil)
        #expect(router.paths[.you] == [.automations, .run("run_1")])
        #expect(router.go(to: .web(path: "/team")) == "/team")
        #expect(router.place == .you, "a web page leaves the app where it was")

        router.fit(compact: false)
        #expect(router.place == .automations && router.paths[.automations] == [.run("run_1")] && router.paths[.you] == [])
        router.fit(compact: true)
        #expect(router.place == .you && router.paths[.you] == [.automations, .run("run_1")])
        router.back()
        router.back()
        router.back()
        #expect(router.place == .you && router.paths[.you] == [], "going back too often changes nothing")
        router.reset()
        #expect(router.place == .live && router.paths.isEmpty && router.problem == nil)
    }

    /// Found on a phone-sized window: an alert opened the list instead of the request it was about.
    @Test func aLinkIsReopenedWhenTheStackDropsItAndNeverAfterSomeoneGoesBack() async throws {
        let router = Router()
        router.fit(compact: true)
        router.show(.approvals, then: .approval("apr_1"))
        router.stackChanged(.approvals, to: [])
        #expect(router.paths[.approvals] == [])
        try await Task.sleep(for: .milliseconds(200))
        #expect(router.paths[.approvals] == [.approval("apr_1")])
        router.appeared(.approval("apr_1"))
        try await Task.sleep(for: .milliseconds(20))
        router.stackChanged(.approvals, to: [])
        try await Task.sleep(for: .milliseconds(200))
        #expect(router.paths[.approvals] == [.approval("apr_1")], "a page can be dropped just after it appears")
        router.appeared(.approval("apr_1"))
        try await Task.sleep(for: .milliseconds(700))
        router.stackChanged(.approvals, to: [])
        try await Task.sleep(for: .milliseconds(200))
        #expect(router.paths[.approvals] == [], "going back stays back")

        router.show(.approvals, then: .approval("apr_2"))
        router.stackChanged(.approvals, to: [])
        router.select(.live)
        try await Task.sleep(for: .milliseconds(200))
        #expect(router.place == .live && router.paths[.approvals] == [], "a tab someone chose wins over a late link")

        router.show(.automations, then: .run("run_1"))
        router.stackChanged(.you, to: [.automations])
        router.show(.approvals, then: .approval("apr_3"))
        try await Task.sleep(for: .milliseconds(200))
        #expect(router.place == .approvals && router.paths[.approvals] == [.approval("apr_3")] && router.paths[.you] == [.automations], "only the newest link is reopened")

        router.show(.feed)
        router.show(.approvals, then: .approval("apr_4"))
        for _ in 0..<8 { router.stackChanged(.approvals, to: []); try await Task.sleep(for: .milliseconds(80)) }
        #expect(router.paths[.approvals] == [], "it gives up rather than fight a stack forever")
    }

    @Test func everyPlaceHasANameAndASymbolThatExists() {
        #expect(Set(Place.allCases.map(\.title)).count == Place.allCases.count)
        #if os(macOS)
        #expect(Place.allCases.allSatisfy { NSImage(systemSymbolName: $0.symbol, accessibilityDescription: nil) != nil })
        #else
        #expect(Place.allCases.allSatisfy { UIImage(systemName: $0.symbol) != nil })
        #endif
        #expect(Place.tabs.allSatisfy(Place.allCases.contains))
    }

    @Test func aFailedReadKeepsWhatWasThereAndALateReplyNeverReplacesANewerOne() async throws {
        let loader = Loader<Int>()
        try await loader.read { 1 }
        await #expect(throws: APIError.self) { try await loader.read { throw APIError(code: "OFFLINE", message: "You're offline.", status: 0) } }
        #expect(loader.value == 1 && loader.error != nil && loader.readAt != nil)
        async let slow: Void = loader.read { try await Task.sleep(for: .milliseconds(120)); return 2 }
        try await Task.sleep(for: .milliseconds(20))
        try await loader.read { 3 }
        try await slow
        #expect(loader.value == 3 && loader.error == nil)
    }

    @Test func oneChangeRunsAtATimeAndSaysHowItWent() async {
        let change = Change()
        async let first = change.run("Done") { try await Task.sleep(for: .milliseconds(80)) }
        try? await Task.sleep(for: .milliseconds(20))
        let second = await change.run("Twice") { Issue.record("A second tap must not start the same change again") }
        #expect(await first && !second && change.notice == "Done")
        let failed = await change.run { throw APIError(code: "X", message: "It didn't work.", status: 400) }
        #expect(!failed && change.error == "It didn't work." && change.notice == nil && !change.isBusy)
        let stopped = await change.run { throw CancellationError() }
        #expect(!stopped && change.error == nil, "closing Apple's sheet is not an error")
    }

    @Test func theLockStartsOffAndSigningOutClearsIt() {
        let before = UserDefaults.standard.object(forKey: Preference.lock)
        defer { UserDefaults.standard.set(before, forKey: Preference.lock) }
        UserDefaults.standard.removeObject(forKey: Preference.lock)
        let off = AppLock()
        off.lock()
        #expect(!off.isOn && !off.isLocked, "a lock nobody turned on never locks")
        UserDefaults.standard.set(true, forKey: Preference.lock)
        let on = AppLock()
        #expect(on.isOn && on.isLocked, "a restarted app starts locked")
        on.reset()
        #expect(!on.isOn && !on.isLocked && !UserDefaults.standard.bool(forKey: Preference.lock))
    }

    @Test func thisBuildSaysWhatItIs() throws {
        #expect(Build.version.wholeMatch(of: /\d+(\.\d+)+ \(\d+\)/) != nil)
        #expect(Build.userAgent.hasPrefix("Gluons/"))
        #expect(["iPhone", "iPad", "Mac OS X"].contains { Build.userAgent.contains($0) }, "the list of sign-ins names the device from this")
        #expect(["sandbox", "production"].contains(Build.pushEnvironment))
        let manifest = try #require(Bundle.main.url(forResource: "PrivacyInfo", withExtension: "xcprivacy"))
        let privacy = try #require(try PropertyListSerialization.propertyList(from: Data(contentsOf: manifest), format: nil) as? [String: Any])
        #expect(privacy["NSPrivacyTracking"] as? Bool == false)
        #expect(Bundle.main.object(forInfoDictionaryKey: "ITSAppUsesNonExemptEncryption") as? Bool == false)
    }
}
