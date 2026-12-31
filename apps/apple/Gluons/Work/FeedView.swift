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
            PageIntro("Updates and decisions from your business.")
            Picker("Show", selection: $showsUnread) { Text("All updates").tag(false); Text("Unread").tag(true) }.choiceStyle().frame(maxWidth: 320, alignment: .leading)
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
        var style = Date.FormatStyle.dateTime.weekday(.wide).month(.wide).day()
        style.timeZone = organization.timeZone
        return day.formatted(style)
    }

    private func post(_ post: FeedDay.Post) -> some View {
        let notice = post.newest, waits = post.needsYou && !setAside.contains(post.id)
        return Card(tone: waits ? .attentionSoft : .surface) {
            Flow(endsAtEdge: true) {
                if waits { Badge("Needs you", tone: .attention, symbol: "hand.point.up.left.fill") } else { Badge(Words.topic(notice.kind)) }
                if post.entries.count > 1 { Badge("\(post.entries.count) times") }
                HStack(spacing: 8) {
                    if post.unread > 0 { Circle().fill(Color.action).frame(width: 8, height: 8).accessibilityLabel("Unread") }
                    Text(Words.ago(notice.createdAt)).font(.caption).foregroundStyle(Color.ink2)
                }
            }
            Text(notice.title).font(.body.weight(.semibold)).fixedSize(horizontal: false, vertical: true)
            if !notice.body.isEmpty { Text(notice.body).font(.callout).foregroundStyle(Color.ink2).fixedSize(horizontal: false, vertical: true).textSelection(.enabled) }
            if let note = emailNote(notice) { Label(note, systemImage: "envelope").font(.caption).foregroundStyle(Color.ink2) }
            if notice.acknowledged, notice.severity == "action" { Text("You acknowledged this.").font(.caption).foregroundStyle(Color.ink2) }
            if post.entries.count > 1 {
                DisclosureGroup("Earlier", isExpanded: Binding(get: { open.contains(post.id) }, set: { if $0 { open.insert(post.id) } else { open.remove(post.id) } })) {
                    ForEach(post.entries.dropFirst()) { entry in
                        VStack(alignment: .leading, spacing: 2) {
                            Text(entry.body.isEmpty ? entry.title : entry.body).font(.callout)
                            Text(Words.when(entry.createdAt)).font(.caption).foregroundStyle(Color.ink2)
                        }
                        .frame(maxWidth: .infinity, alignment: .leading).padding(.top, 6)
                    }
                }
                .font(.callout)
            }
            actions(post, waits: waits)
        }
        .accessibilityIdentifier("post")
    }

    @ViewBuilder private func actions(_ post: FeedDay.Post, waits: Bool) -> some View {
        let notice = post.newest
        Flow { buttons(post, notice, waits) }.disabled(change.isBusy)
    }

    @ViewBuilder private func buttons(_ post: FeedDay.Post, _ notice: Notice, _ waits: Bool) -> some View {
        if let link = notice.link, link != "/", let destination = Destination(path: link) {
            Button(waits ? "Review" : "Open") {
                if post.unread > 0 { mark(post) }
                if let path = router.go(to: destination) { openURL(model.configuration.webPage(path)) }
            }
            .buttonStyle(SecondaryButton())
        }
        if waits, organization.can(.acknowledgeAlerts) {
            Button("Acknowledge") { settle(post, acknowledge: true) }.buttonStyle(.secondary)
            Button("Not now") { setAside.insert(post.id) }.buttonStyle(.borderless).foregroundStyle(Color.ink2)
        } else if post.unread > 0 {
            Button("Mark read") { settle(post, acknowledge: false) }.buttonStyle(.borderless)
        }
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

    private func refresh(_ post: FeedDay.Post, acknowledged: Bool) {
        let ids = Set(post.entries.map(\.id))
        let settle = { (notice: inout Notice) in
            guard ids.contains(notice.id) else { return }
            notice.read = true
            if acknowledged { notice.acknowledged = true }
        }
        for at in older.indices { settle(&older[at]) }
        loader.update { page in page = FeedPage(notifications: page.notifications.map { var notice = $0; settle(&notice); return notice }, nextCursor: page.nextCursor) }
    }
}
