import GluonsKit
import SwiftUI

struct FeedView: View {
    @Environment(AppModel.self) private var model
    @Environment(Router.self) private var router
    @Environment(\.openURL) private var openURL
    let organization: Organization
    @State private var loader = Loader<FeedPage>()
    /// Older pages stay out of the reader, so a refresh never drops what someone scrolled to.
    @State private var older: [Notice] = []
    @State private var olderCursor: String?
    @State private var hasOlder = false
    @State private var showsUnread = false
    @State private var open: Set<String> = []
    @State private var setAside: Set<String> = []
    @State private var change = Change()

    var body: some View {
        Page {
            Picker("Show", selection: $showsUnread) { Text("All").tag(false); Text("Unread").tag(true) }.choiceStyle().frame(maxWidth: 320, alignment: .leading)
            Outcome(change: change)
            if loader.value != nil { days }
        }
        .pageTitle("Feed")
        .loads(loader) { try await $0.feed() }
    }

    private var entries: [Notice] {
        let newest = loader.value?.notifications ?? []
        let known = Set(newest.map(\.id))
        return (newest + older.filter { !known.contains($0.id) }).filter { !showsUnread || !$0.read || $0.needsYou }
    }

    @ViewBuilder private var days: some View {
        let days = FeedDay.group(entries, timeZone: organization.timeZone)
        if days.isEmpty { Card { EmptyNote(title: showsUnread ? "You're all caught up" : "Your feed is quiet", text: "Updates show here as your automations work.", symbol: "tray") } }
        ForEach(days) { day in
            Text(name(of: day.date)).font(.headline).padding(.top, 4).accessibilityAddTraits(.isHeader)
            ForEach(day.posts) { post($0) }
        }
        if hasOlder ? olderCursor != nil : loader.value?.nextCursor != nil {
            Button("Load older updates") { Task { await change.run(model: model) {
                guard let business = model.business, let page = try await business.feed(before: hasOlder ? olderCursor : loader.value?.nextCursor) as FeedPage? else { return }
                let known = Set(older.map(\.id))
                older += page.notifications.filter { !known.contains($0.id) }
                olderCursor = page.nextCursor
                hasOlder = true
            } } }
            .buttonStyle(.secondaryWide).disabled(change.isBusy)
        }
    }

    private func name(of day: Date) -> String {
        var calendar = Calendar.current
        calendar.timeZone = organization.timeZone
        if calendar.isDateInToday(day) { return "Today" }
        if calendar.isDateInYesterday(day) { return "Yesterday" }
        // A day this week is known by its name.
        var style = Date.now.timeIntervalSince(day) < 6 * 86_400 ? Date.FormatStyle.dateTime.weekday(.wide) : .dateTime.weekday(.wide).month(.wide).day()
        style.timeZone = organization.timeZone
        return day.formatted(style)
    }

    private func post(_ post: FeedDay.Post) -> some View {
        let notice = post.newest, waits = post.needsYou && !setAside.contains(post.id)
        return Card(tone: waits ? .attentionSoft : .surface) {
            HStack(alignment: .top, spacing: 12) {
                Tile(symbol: Self.symbol(notice.kind), tone: waits ? .attention : .action)
                VStack(alignment: .leading, spacing: 2) {
                    HStack(alignment: .top, spacing: 8) {
                        Flow(spacing: 6) {
                            Text(waits ? "Needs you" : Words.topic(notice.kind)).fontWeight(.semibold).foregroundStyle(waits ? Color.attention : Color.ink2)
                            Text(Words.ago(notice.createdAt))
                            if notice.sample == true { Text("Demo data") }
                            if post.entries.count > 1 { Badge("\(post.entries.count) times") }
                        }
                        .font(.subheadline).foregroundStyle(Color.ink2)
                        Spacer(minLength: 0)
                        if post.unread > 0 { Circle().fill(Color.action).frame(width: 8, height: 8).padding(.top, 6).accessibilityHidden(true) }
                        more(post)
                    }
                    // VoiceOver hears it with the title. A dot this small is hard to land on.
                    Text(notice.title).font(.body.weight(.semibold)).fixedSize(horizontal: false, vertical: true)
                        .accessibilityAddTraits(.isHeader).accessibilityValue(post.unread > 0 ? "Unread" : "")
                }
            }
            if !notice.text.isEmpty { Text(notice.text).fixedSize(horizontal: false, vertical: true).textSelection(.enabled) }
            Shirts(designs: notice.designs ?? [], height: (notice.designs ?? []).count > 1 ? 136 : 208)
            if let note = emailNote(notice) { Label(note, systemImage: "envelope").font(.caption).foregroundStyle(Color.ink2) }
            if notice.acknowledged, notice.severity == "action" {
                Label(notice.outcome ?? "You acknowledged this.", systemImage: "checkmark.circle.fill").font(.callout.weight(.medium)).foregroundStyle(Color.action).accessibilityIdentifier("outcome")
            }
            if open.contains(post.id) { earlier(post) }
            if waits { Flow { decisions(post, notice) }.disabled(change.isBusy) }
        }
        .accessibilityIdentifier("post")
    }

    private static func symbol(_ kind: String) -> String {
        switch kind {
        case "order_received": "bag"
        case "cost_drift": "chart.line.uptrend.xyaxis"
        case "shipping_exception": "shippingbox"
        case "social_drafts": "megaphone"
        case "draft_ready": "doc.text"
        case "plan_ready": "square.stack.3d.up"
        case "connection_ready": "link"
        case "return_requested": "arrow.uturn.backward"
        case "approval_requested": "checkmark.seal"
        default: "bell"
        }
    }

    @ViewBuilder private func earlier(_ post: FeedDay.Post) -> some View {
        ForEach(post.entries.dropFirst()) { entry in
            Divider()
            VStack(alignment: .leading, spacing: 2) {
                Text(entry.text.isEmpty ? entry.title : entry.text).font(.callout)
                Text(Words.when(entry.createdAt)).font(.caption).foregroundStyle(Color.ink2)
            }
        }
    }

    /// What someone rarely needs stays out of the post itself.
    @ViewBuilder private func more(_ post: FeedDay.Post) -> some View {
        let notice = post.newest, page = notice.link.flatMap { $0 == "/" ? nil : Destination(path: $0) }
        if page != nil || post.unread > 0 || post.entries.count > 1 {
            Menu {
                if let page { Button("Open what this is about", systemImage: "arrow.up.forward") { follow(page, from: post) } }
                if post.unread > 0 { Button("Mark as read", systemImage: "envelope.open") { settle(post, acknowledge: false) } }
                if post.entries.count > 1 {
                    Button(open.contains(post.id) ? "Hide earlier ones" : "Show earlier ones", systemImage: "clock.arrow.circlepath") { if open.remove(post.id) == nil { open.insert(post.id) } }
                }
            } label: { Image(systemName: "ellipsis").frame(width: 28, height: 20).contentShape(.rect.inset(by: -8)) }
                .menuIndicator(.hidden).menuStyle(.button).buttonStyle(.plain).foregroundStyle(Color.ink2).fixedSize().disabled(change.isBusy)
                .accessibilityLabel("More about \(notice.title)")
        }
    }

    @ViewBuilder private func decisions(_ post: FeedDay.Post, _ notice: Notice) -> some View {
        let page = notice.link.flatMap { $0 == "/" ? nil : Destination(path: $0) }
        if organization.can(.acknowledgeAlerts), let choices = notice.choices, !choices.isEmpty {
            ForEach(choices) { choice in
                if choice.id == choices.first?.id { Button(choice.label) { choose(choice, post) }.buttonStyle(.primary).accessibilityIdentifier("choice-\(choice.id)") }
                else { Button(choice.label) { choose(choice, post) }.buttonStyle(.secondary).accessibilityIdentifier("choice-\(choice.id)") }
            }
        } else {
            if let page, page != .live { Button("Review") { follow(page, from: post) }.buttonStyle(.primary) }
            if organization.can(.acknowledgeAlerts) {
                Button("Acknowledge") { settle(post, acknowledge: true) }.buttonStyle(.secondary)
                Button("Not now") { setAside.insert(post.id) }.buttonStyle(.secondary)
            }
        }
    }

    private func follow(_ page: Destination, from post: FeedDay.Post) {
        if post.unread > 0 { mark(post) }
        if let path = router.go(to: page) { openURL(model.configuration.webPage(path)) }
    }

    /// The answer belongs to the newest entry. Older repeats of the same alert are settled with it.
    private func choose(_ choice: Notice.Choice, _ post: FeedDay.Post) {
        Task { await change.run(model: model) {
            guard let business = model.business else { return }
            let outcome = try await business.choose(choice, for: post.newest.id)
            for entry in post.entries.dropFirst() where entry.needsYou { try await business.acknowledge(entry.id) }
            refresh(post, acknowledged: true, outcome: outcome)
            model.changed()
        } }
    }

    private func emailNote(_ notice: Notice) -> String? {
        switch notice.email {
        case "grouped": "No separate email, because many came at once"
        case "not_sent": "No email went out. Check the addresses in Team & security."
        default: nil
        }
    }

    private func mark(_ post: FeedDay.Post) {
        guard let business = model.business else { return }
        Task { for entry in post.entries where !entry.read { do { try await business.markRead(entry.id) } catch { return await model.noticed(error) } } ; refresh(post, acknowledged: false) }
    }

    private func settle(_ post: FeedDay.Post, acknowledge: Bool) {
        Task { await change.run(model: model) {
            guard let business = model.business else { return }
            for entry in post.entries {
                if acknowledge, entry.needsYou { try await business.acknowledge(entry.id) }
                if !entry.read { try await business.markRead(entry.id) }
            }
            refresh(post, acknowledged: acknowledge)
            model.changed()
        } }
    }

    private func refresh(_ post: FeedDay.Post, acknowledged: Bool, outcome: String? = nil) {
        let ids = Set(post.entries.map(\.id))
        let settle = { (notice: inout Notice) in
            guard ids.contains(notice.id) else { return }
            notice.read = true
            if acknowledged { notice.acknowledged = true }
            if notice.id == post.newest.id, let outcome { notice.outcome = outcome }
        }
        for at in older.indices { settle(&older[at]) }
        loader.update { page in page = FeedPage(notifications: page.notifications.map { var notice = $0; settle(&notice); return notice }, nextCursor: page.nextCursor) }
    }
}
