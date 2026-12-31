import Foundation
import Testing
@testable import GluonsKit

@Suite struct RecordTests {
    @Test func storedFieldNamesAndBigNumbersSurviveDecoding() throws {
        // The decoder turns snake_case into camelCase for named models. A stored record must keep its own names.
        struct Holder: Decodable { let recordsAfter: JSONValue; let runCounts: [String: Int] }
        let value: Holder = try decode(#"{"records_after":{"unit_price_minor":8900,"deep_list":[{"line_no":1}],"big":9007199254740993,"flag":true,"none":null,"rate":0.1},"run_counts":{"waiting_approval":2}}"#)
        #expect(value.recordsAfter["unit_price_minor"] == 8900)
        #expect(value.recordsAfter["deep_list"]?.array?.first?["line_no"] == 1)
        #expect(value.recordsAfter["big"] == .integer(9_007_199_254_740_993))
        #expect(value.recordsAfter["flag"] == true)
        #expect(value.recordsAfter["none"] == .null)
        #expect(value.runCounts["waiting_approval"] == 2)
        #expect(value.recordsAfter.prettyPrinted.contains("\"rate\" : 0.1"))
    }

    @Test(arguments: [("2026-03-04T10:00:00.123456+00:00", 1_772_618_400.123456), ("2026-03-04T10:00:00+00:00", 1_772_618_400), ("2026-03-04T10:00:00Z", 1_772_618_400),
                      ("2026-03-04T15:30:00.5+05:30", 1_772_618_400.5)])
    func timestampsAreReadToTheMicrosecond(_ text: String, _ seconds: Double) throws {
        #expect(abs(try #require(Timestamp.parse(text)).timeIntervalSince1970 - seconds) < 0.00001)
    }

    @Test(arguments: ["", "yesterday", "2026-03-04", "2026-13-04T10:00:00Z", ".5"]) func otherTextIsNotATimestamp(_ text: String) { #expect(Timestamp.parse(text) == nil) }

    @Test func aRequestAndThePostAboutItAreOneThing() throws {
        let about = { (link: String?) in try notice("n", "2026-03-04T10:00:00Z", link: link).isAbout(["apr_1", "apr_2"]) }
        #expect(try about("/approvals/apr_1") && about("/approvals/apr_2?from=email"))
        for link in [nil, "/approvals", "/approvals/apr_3", "/live", "/incidents/apr_1", "https://elsewhere.example/approvals/apr_1"] { #expect(try !about(link), "\(link ?? "no link")") }
    }

    @Test func amountsFollowTheirCurrency() {
        // Yen has no smaller unit and dinar has three digits. Dividing both by 100 would misstate what is approved.
        #expect(Words.amount(minor: 17_800, currency: "USD").filter(\.isNumber) == "17800")
        #expect(Words.amount(minor: 17_800, currency: "JPY").filter(\.isNumber) == "17800")
        #expect(!Words.amount(minor: 17_800, currency: "JPY").contains("178.00"))
        #expect(Words.amount(minor: 17_800, currency: "KWD").filter(\.isNumber) == "17800")
        #expect(Words.amount(minor: 17_800, currency: "KWD").contains("800"))
        #expect(Words.amount(minor: 5, currency: "USD").filter(\.isNumber) == "005")
        #expect(Words.amount(minor: -250, currency: "USD").filter(\.isNumber) == "250")
        #expect(Words.amount(minor: 90_071_992_547_409_93, currency: "USD").filter(\.isNumber) == "9007199254740993")
    }

    @Test func anOrderReadsAsWordsAndLosesNothing() throws {
        let order: JSONValue = ["currency": "USD", "customer": "Harbor Bistro", "delivery_date": "2026-03-05", "note": "", "source_hash": "abc", "confirmed": true,
                                "items": [["sku": "FISH-1", "quantity": 2, "unit_price_minor": 8900], ["sku": "RICE-2", "quantity": 1, "unit_price_minor": 3100]]]
        let facts = Facts.read(order)
        #expect(facts.map(\.id) == ["customer", "items", "delivery_date", "confirmed", "source_hash"])
        #expect(facts.first { $0.id == "confirmed" }?.value == .text("Yes"))
        guard case .table(let columns, let rows) = facts[1].value else { Issue.record("Items should be a table"); return }
        #expect(columns == ["Item", "Quantity", "Price each"])
        #expect(rows.map(\.first) == ["FISH-1", "RICE-2"])
        #expect(rows[0][2] == Words.amount(minor: 8900))
        #expect(Facts.read(["a": [["x": ["y": 1]], ["x": 2]]]).first?.value == .groups([[Fact(id: "x", label: "X", value: .group([Fact(id: "y", label: "Y", value: .text("1"))]))], [Fact(id: "x", label: "X", value: .text("2"))]]))
        #expect(Facts.read(["mixed": [1, ["b": 2]]]).first.map { if case .text(let text) = $0.value { text.contains("\"b\"") } else { false } } == true)
        #expect(Facts.read(nil).isEmpty && Facts.read("text").isEmpty)
    }

    @Test func onlyWhatDiffersIsShownAsAChange() {
        let before: JSONValue = ["qty": 1, "same": "x", "gone": "y", "currency": "EUR"], after: JSONValue = ["qty": 2, "same": "x", "new_minor": 100, "currency": "EUR"]
        let changes = Facts.changes(from: before, to: after)
        #expect(changes.map(\.id) == ["qty", "gone", "new_minor"])
        #expect(changes[0].before == .text("1") && changes[0].after == .text("2"))
        #expect(changes[1].after == nil && changes[2].before == nil)
        #expect(changes[2].after == .text(Words.amount(minor: 100, currency: "EUR")))
        // A changed currency changes every amount, so it can never be left out.
        #expect(Facts.changes(from: ["total_minor": 100, "currency": "USD"], to: ["total_minor": 100, "currency": "JPY"]).map(\.id) == ["currency"])
    }

    @Test func daysNeverSlip() throws {
        let day = try #require(Facts.day("2026-03-01"))
        #expect(Facts.dayText(day) == "2026-03-01")
        #expect(["2026-02-30", "2026-3-1", "20260301", "2026-03-01T", "abcd-ef-gh"].allSatisfy { Facts.day($0) == nil })
    }

    @Test func aReceiptOnlySaysConfirmedAfterAReadback() throws {
        #expect(ReceiptSummary(try receipt(status: "succeeded", verified: true)).tone == .confirmed)
        for status in ["succeeded", "uncertain", "pending", "failed", "preview", "not_applied", "closed_unverified", "mismatch", "something_new"] {
            let summary = ReceiptSummary(try receipt(status: status))
            #expect(summary.tone != .confirmed && summary.state != "Confirmed", "\(status) is not proof")
        }
        #expect(try receipt(status: "succeeded").amount == Words.amount(minor: 17_800, currency: "EUR"))
    }

    @Test func eventsAndDevicesReadLikeSentences() throws {
        let sent: RunEvent = try decode(#"{"seq":1,"type":"action.executed","engine":"e","data":{"action":"erp.order.create","verified":false},"at":"2026-03-04T10:00:00Z"}"#)
        #expect(Words.event(sent) == "Sent, not confirmed yet: create an order")
        let agents = ["Gluons/1.0 (1) iPhone; iOS 26.0": "Gluons app on iPhone", "Gluons/1.0 (1) Mac OS X; 26.6": "Gluons app on Mac",
                      "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/26.0 Safari/605.1.15": "Safari on Mac",
                      "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/140.0 Safari/537.36 Edg/140.0": "Edge on Windows", "": "Unknown device"]
        for (agent, name) in agents {
            let device: SignedInDevice = try decode(#"{"id":"s","ip":null,"user_agent":"\#(agent)","created_at":"2026-03-04T10:00:00Z","last_seen_at":null}"#)
            #expect(device.name == name)
        }
    }

    @Test func theFeedFoldsRepeatsWithinADayOfTheBusiness() throws {
        // 06:30 UTC is still the evening before in Los Angeles.
        let entries = [try notice("n1", "2026-03-04T06:30:00+00:00"), try notice("n2", "2026-03-04T06:40:00+00:00", read: true),
                       try notice("n3", "2026-03-04T20:00:00+00:00"), try notice("n4", "2026-03-04T20:00:00+00:00", severity: "info")]
        let west = FeedDay.group(entries, timeZone: try #require(TimeZone(identifier: "America/Los_Angeles")))
        #expect(west.map { $0.posts.map(\.entries.count) } == [[1, 1], [2]])
        #expect(west[1].posts[0].newest.id == "n2" && west[1].posts[0].unread == 1 && west[1].posts[0].needsYou)
        #expect(FeedDay.group(entries, timeZone: .gmt).map(\.posts.count) == [2])
        let later = FeedDay.group(entries + [try notice("n5", "2026-03-04T06:50:00+00:00")], timeZone: try #require(TimeZone(identifier: "America/Los_Angeles")))
        #expect(later[1].posts[0].id == west[1].posts[0].id, "an open post stays open when a repeat arrives")
        #expect(FeedDay.group([], timeZone: .gmt).isEmpty)
    }

    @Test func theWeekCountsUTCDays() throws {
        let report: WeekReport = try decode(#"{"daily_runs_utc":{"2026-03-04":3,"2026-02-26":1,"2026-02-25":9},"denominators":{"runs":4,"verified_actions":0},"pending_approvals":0}"#)
        #expect(report.days(until: try #require(Timestamp.parse("2026-03-04T00:30:00Z"))) == [1, 0, 0, 0, 0, 0, 3])
    }
}
