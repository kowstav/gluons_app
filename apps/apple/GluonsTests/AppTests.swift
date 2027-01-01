import Foundation
import SwiftUI
import GluonsKit
import Testing
@testable import Gluons

#if os(macOS)
typealias PlatformPicture = NSImage
#else
typealias PlatformPicture = UIImage
#endif

nonisolated let control = ProcessInfo.processInfo.environment["GLUONS_TEST_CONTROL"] ?? ""

/// These run inside the real app, one at a time, because there is one of it.
@MainActor @Suite(.serialized)
struct AppTests {
    @Test(.enabled(if: !control.isEmpty, "Start scripts/test_server.py and set GLUONS_TEST_API and GLUONS_TEST_CONTROL"), .timeLimit(.minutes(10)))
    func everyScreenShowsRealWork() async throws {
        var names: [String] = []
        var tour = Tour(control: control) { name, data in
            names.append(name)
            Attachment.record(data, named: "\(name).png")
        }
        try await tour.run()
        #expect(names.count >= 20)
        #expect(tour.unclear.isEmpty, Comment(rawValue: tour.unclear.joined(separator: "\n")))
    }

    @Test(.enabled(if: ProcessInfo.processInfo.environment["GLUONS_STORE_PICTURES"] != nil, "scripts/test.sh --pictures takes these"), .timeLimit(.minutes(10)))
    func picturesForTheStore() async throws {
        var tour = Tour(control: control) { name, data in Attachment.record(data, named: "\(name).png") }
        try await tour.store()
    }

    @Test func aLinkOpensTheRightScreenOnAPhoneAndOnAWideScreen() {
        let router = Router()
        router.fit(compact: true)
        #expect(router.go(to: .approvals(id: "apr_1")) == nil)
        // A phone has three tabs, so a request opens above its list on Live, where it was waiting.
        #expect(router.place == .live && router.paths[.live] == [.approvals, .approval("apr_1")])
        #expect(router.go(to: .problems(id: "inc_1")) == nil)
        #expect(router.place == .live && router.paths[.live] == [.problems] && router.problem == "inc_1")
        #expect(router.go(to: .store(plan: "lpl_1")) == nil)
        #expect(router.place == .live && router.paths[.live] == [.store("lpl_1")])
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
        router.stackChanged(.live, to: [])
        #expect(router.paths[.live] == [])
        try await Task.sleep(for: .milliseconds(200))
        #expect(router.paths[.live] == [.approvals, .approval("apr_1")])
        router.appeared(.approval("apr_1"))
        try await Task.sleep(for: .milliseconds(20))
        router.stackChanged(.live, to: [])
        try await Task.sleep(for: .milliseconds(200))
        #expect(router.paths[.live] == [.approvals, .approval("apr_1")], "a page can be dropped just after it appears")
        router.appeared(.approval("apr_1"))
        try await Task.sleep(for: .milliseconds(700))
        router.stackChanged(.live, to: [])
        try await Task.sleep(for: .milliseconds(200))
        #expect(router.paths[.live] == [], "going back stays back")

        router.show(.approvals, then: .approval("apr_2"))
        router.stackChanged(.live, to: [])
        router.select(.feed)
        try await Task.sleep(for: .milliseconds(200))
        #expect(router.place == .feed && router.paths[.live] == [], "a tab someone chose wins over a late link")

        router.show(.automations, then: .run("run_1"))
        router.stackChanged(.you, to: [.automations])
        router.show(.approvals, then: .approval("apr_3"))
        try await Task.sleep(for: .milliseconds(200))
        #expect(router.place == .live && router.paths[.live] == [.approvals, .approval("apr_3")] && router.paths[.you] == [.automations], "only the newest link is reopened")

        router.show(.feed)
        router.show(.approvals, then: .approval("apr_4"))
        for _ in 0..<8 { router.stackChanged(.live, to: []); try await Task.sleep(for: .milliseconds(80)) }
        #expect(router.paths[.live] == [], "it gives up rather than fight a stack forever")
    }

    @Test func everyPlaceHasANameAndASymbolThatExists() {
        #expect(Set(Place.allCases.map(\.title)).count == Place.allCases.count)
        #if os(macOS)
        #expect(Place.allCases.allSatisfy { NSImage(systemSymbolName: $0.symbol, accessibilityDescription: nil) != nil })
        #else
        #expect(Place.allCases.allSatisfy { UIImage(systemName: $0.symbol) != nil })
        #endif
        #expect(Place.tabs == [.live, .feed, .you], "three pages, the same as Gluons Web")
        #expect(Set(Place.tabs + Place.more) == Set(Place.allCases) && Place.more.allSatisfy { $0.onPhone != nil }, "nothing is out of reach")
        #expect(["NightOwl", "SlowTide", "DayOne"].allSatisfy { PlatformPicture(named: $0) != nil } && ["night_owl", "slow_tide", "day_one"].allSatisfy(Shirts.has))
        #expect(!Shirts.has("https://elsewhere.example/a.png") && !Shirts.has(""), "a name from the server can't choose any other picture")
    }

    /// SwiftUI draws an animation on a thread of its own and asks for colours, layouts and page titles there. A colour that only
    /// answered on the main thread closed the iPhone app while someone signed in.
    @Test func coloursLayoutsAndTitlesAnswerAwayFromTheMainThread() async {
        let colour = PlatformColor.adaptive(light: 0xFF0000, dark: 0x0000FF)
        let seen = await Task.detached {
            #expect(pthread_main_np() == 0)
            var title: String? = "Underneath"
            PageTitle.reduce(value: &title) { "On top" }
            #expect(title == "On top" && Flow(spacing: 4).spacing == 4)
            var red: [CGFloat] = []
            #if os(macOS)
            for name in [NSAppearance.Name.aqua, .darkAqua] { NSAppearance(named: name)?.performAsCurrentDrawingAppearance { red.append(colour.usingColorSpace(.sRGB)?.redComponent ?? -1) } }
            #else
            for style in [UIUserInterfaceStyle.light, .dark] {
                var part: CGFloat = -1
                colour.resolvedColor(with: UITraitCollection(userInterfaceStyle: style)).getRed(&part, green: nil, blue: nil, alpha: nil)
                red.append(part)
            }
            #endif
            return red
        }.value
        #expect(seen == [1, 0], "light, then dark")
    }

    @Test func waitingEndsWhenItComesTrueAndGivesUpWhenItNeverDoes() async throws {
        var asked = 0
        #expect(try await appears(within: .seconds(5)) { asked += 1; return asked == 3 } && asked == 3)
        #expect(try await !appears(within: .milliseconds(80)) { false })
        // A plain function handed on from somewhere else has to stay on the main thread too.
        func hand(on isDone: @MainActor () -> Bool) async throws -> Bool { try await appears(within: .seconds(5), isDone) }
        #expect(try await hand { Thread.isMainThread })
    }

    /// At one text size on an iPhone, a badge that had been given no room covered the title of its post.
    @Test func aWrappedLineBreaksInTheSamePlacesWhenItIsPlaced() {
        var random = SystemRandomNumberGenerator(), different = 0
        let flow = Flow(spacing: 6)
        for _ in 0..<20_000 {
            let room = CGFloat.random(in: 120...400, using: &random)
            // Something wider than the room is measured again at the room's width before it gets here.
            let sizes = (0..<4).map { _ in CGSize(width: min(room, CGFloat(Int.random(in: 30...900, using: &random)) / 3 * 1.1), height: 20) }
            let asked = flow.lines(sizes, within: room), placed = flow.lines(sizes, within: asked.map(\.width).max() ?? 0)
            if asked.map(\.items.count) != placed.map(\.items.count) { different += 1 }
        }
        #expect(different == 0, "\(different) of 20000 broke differently the second time")
        #expect(flow.lines([CGSize(width: 50, height: 20), CGSize(width: 50, height: 20)], within: 106).count == 1 && flow.lines([CGSize(width: 50, height: 20), CGSize(width: 50, height: 20)], within: 105).count == 2, "it still wraps when there is no room")
    }

    /// 4.5 to 1 is the least that stays easy to read. The thin layer behind a button or a badge takes some of it away.
    @Test(arguments: [ColorScheme.light, .dark]) func wordsStayReadableOnEveryGround(scheme: ColorScheme) {
        var environment = EnvironmentValues()
        environment.colorScheme = scheme
        func parts(_ color: Color) -> (rgb: [Double], alpha: Double) { let it = color.resolve(in: environment); return ([it.red, it.green, it.blue].map(Double.init), Double(it.opacity)) }
        func light(_ rgb: [Double]) -> Double { zip([0.2126, 0.7152, 0.0722], rgb).map { $0 * ($1 <= 0.04045 ? $1 / 12.92 : pow(($1 + 0.055) / 1.055, 2.4)) }.reduce(0, +) }
        func contrast(_ one: [Double], _ other: [Double]) -> Double { let pair = [light(one), light(other)].sorted(); return (pair[1] + 0.05) / (pair[0] + 0.05) }
        #expect(abs(contrast([0, 0, 0], [1, 1, 1]) - 21) < 0.01 && contrast(parts(.canvas).rgb, parts(.canvas).rgb) == 1, "the measure itself")
        let words: [(String, Color)] = [("ink", .ink), ("ink2", .ink2), ("action", .action), ("attention", .attention), ("danger", .danger)]
        for (ground, base) in [("canvas", Color.canvas), ("surface", .surface), ("attentionSoft", .attentionSoft)] {
            let under = parts(base).rgb
            for (name, color) in words {
                let wash = parts(Wash(color).resolve(in: environment)), ink = parts(color).rgb
                let washed = zip(ink, under).map { $0 * wash.alpha + $1 * (1 - wash.alpha) }
                #expect(wash.alpha > 0 && contrast(ink, under) >= 4.5 && contrast(ink, washed) >= 4.5, "\(name) on \(ground): \(contrast(ink, under)) plain, \(contrast(ink, washed)) washed")
            }
        }
        #expect(contrast(parts(.onAction).rgb, parts(.action).rgb) >= 4.5 && contrast([1, 1, 1], parts(.brand).rgb) >= 4.5)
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
