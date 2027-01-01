import Foundation
import Testing
@testable import GluonsKit

@Suite struct LinkTests {
    @Test(arguments: [("/", Destination.feed), ("/live", .live), ("/profile", .you), ("/connections", .connections), ("/approvals", .approvals(id: nil)),
                      ("/approvals/apr_1f", .approvals(id: "apr_1f")), ("/incidents/inc_2", .problems(id: "inc_2")), ("/store/lpl_1", .store(plan: "lpl_1")), ("/tasks/aut_3", .automation(id: "aut_3")),
                      ("/automations/aut_3", .automation(id: "aut_3")), ("/tasks/aut_3/runs/run_4", .run(id: "run_4")), ("/runs/run_4?x=1#y", .run(id: "run_4")),
                      ("/tasks/aut_3/policy", .web(path: "/tasks/aut_3/policy")), ("/providers?tab=events", .web(path: "/providers?tab=events")), ("/data", .web(path: "/data"))])
    func everyLinkTheServerSendsOpensSomewhere(_ path: String, _ expected: Destination) { #expect(Destination(path: path) == expected) }

    @Test(arguments: ["", "live", "//evil.example/approvals", "https://evil.example", "/approvals/../../x", "/a\\b", "/a\nb", "/a b", "/approvals/%2e%2e", "/" + String(repeating: "a", count: 600)])
    func anythingThatIsNotAPlainPageIsRefused(_ path: String) { #expect(Destination(path: path) == nil) }

    @Test func aStrangeIdentifierNeverReachesTheAPI() { #expect(Destination(path: "/approvals/a;b") == .web(path: "/approvals/a;b")) }

    @Test func onlyThisBuildsWebsiteCanOpenAPage() throws {
        let own = try ServerConfiguration(api: "https://app.example/api", web: "https://app.example", allowsLocalServer: false)
        #expect(Destination(url: URL(string: "https://app.example/approvals/apr_1")!, configuration: own) == .approvals(id: "apr_1"))
        #expect(Destination(url: URL(string: "https://app.example")!, configuration: own) == .feed)
        for other in ["http://app.example/live", "https://app.example.evil.example/live", "https://evil.example/live", "https://me@app.example/live", "https://app.example:8443/live", "gluons://live"] {
            #expect(Destination(url: URL(string: other)!, configuration: own) == nil)
        }
        #expect(own.webPage("/providers?tab=events").absoluteString == "https://app.example/providers?tab=events")
        #expect(own.webPage("//evil.example").absoluteString == "https://app.example/")
        #expect(own.webPage("https://evil.example").absoluteString == "https://app.example/")
    }

    @Test func aReleaseBuildNeedsASecureAddress() {
        let make = { (api: String?, web: String?, local: Bool) in try ServerConfiguration(api: api, web: web, allowsLocalServer: local) }
        for missing in [nil, "", "  ", "not a url", "https://", "https://a.example?x=1", "https://user@a.example"] {
            #expect(throws: ServerConfiguration.Problem.self) { try make(missing, "https://a.example", false) }
        }
        #expect(throws: ServerConfiguration.Problem.notSecure("http://localhost:8000")) { try make("http://localhost:8000", "https://a.example", false) }
        #expect(throws: ServerConfiguration.Problem.notSecure("http://a.example")) { try make("http://a.example", "https://a.example", true) }
        #expect(throws: Never.self) { try make("http://localhost:8000", "http://localhost:3000", true) }
    }

    @Test func anAlertNamesABusinessAndAPageAndNothingElse() {
        let message = { (link: Any?) in PushMessage(userInfo: ["aps": [:] as [String: Any], "gluons": ["organization_id": "org_1", "notification_id": "ntf_1", "link": link as Any]]) }
        #expect(message("/approvals/apr_1")?.destination == .approvals(id: "apr_1"))
        #expect(message("https://evil.example")?.destination == .feed)
        #expect(message(7)?.destination == .feed)
        #expect(PushMessage(userInfo: ["gluons": ["link": "/live"]]) == nil)
        #expect(PushMessage(userInfo: [:]) == nil)
    }

    @Test func aPasskeyChallengeForAnotherSiteIsRefused() throws {
        let bytes = Data(0..<32), text = PasskeyCoding.encode(bytes)
        let signIn = PasskeyChallenge(challengeId: "wac_1", options: ["challenge": .string(text), "rpId": "app.example"])
        #expect(try PasskeyCoding.read(signIn, host: "app.example", enrolling: false).challenge == bytes)
        #expect(throws: APIError.self) { try PasskeyCoding.read(signIn, host: "evil.example", enrolling: false) }
        #expect(throws: APIError.self) { try PasskeyCoding.read(signIn, host: "app.example", enrolling: true) }
        let enroll = PasskeyChallenge(challengeId: "wac_1", options: ["challenge": .string(text), "rp": ["id": "app.example", "name": "Gluons"], "user": ["id": .string(PasskeyCoding.encode(Data("usr_1".utf8))), "name": "a@b.example"]])
        #expect(try PasskeyCoding.read(enroll, host: "app.example", enrolling: true).user == Data("usr_1".utf8))
        for length in 0..<70 { let data = Data((0..<length).map { UInt8(truncatingIfNeeded: $0 &* 37) }); #expect(PasskeyCoding.decode(PasskeyCoding.encode(data)) == data) }
    }
}
