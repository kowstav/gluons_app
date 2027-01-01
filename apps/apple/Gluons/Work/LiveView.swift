import GluonsKit
import SwiftUI

/// What the business is doing right now: this week's sales, the one thing that waits for a person, the shop and what runs.
struct LiveView: View {
    @Environment(AppModel.self) private var model
    @Environment(Router.self) private var router
    @Environment(Inbox.self) private var inbox
    @Environment(\.isWide) private var isWide
    let organization: Organization
    @State private var loader = Loader<Live>()
    @State private var change = Change()
    @State private var pausing: Work?

    struct Live {
        var week: WeekReport?
        var notices: [Notice]
        var automations: [Automation]
        var plans: [LaunchPlan]
        var shop: StorePreview?

        var working: [Work] { automations.filter(\.isUnderWay).map(Work.automation) + plans.filter(\.isUnderWay).map(Work.plan) }
        var notStarted: Int { automations.count(where: \.hasNotStarted) }
    }

    enum Work: Identifiable {
        case automation(Automation), plan(LaunchPlan)
        var id: String { switch self { case .automation(let item): item.id; case .plan(let item): item.id } }
        var name: String { switch self { case .automation(let item): item.name; case .plan(let item): item.goal } }
        var status: String { switch self { case .automation(let item): item.status == "active" ? "On" : StatusBadge.words(item.status); case .plan(let item): "Launch plan · \(Words.human((item.branchStatus ?? item.stage).lowercased()))" } }
        var symbol: String { switch self { case .automation(let item): item.isTrial ? "clock" : "waveform.path.ecg"; case .plan: "square.stack.3d.up" } }
    }

    var body: some View {
        Page {
            if let live = loader.value { content(live) }
        }
        .pageTitle("Live")
        .toolbar { if !isWide, organization.can(.emergencyStop), !organization.isStopped { StopEverythingButton(organization: organization) } }
        .confirmationDialog("Pause \(pausing?.name ?? "")?", isPresented: Binding(get: { pausing != nil }, set: { if !$0 { pausing = nil } }), titleVisibility: .visible, presenting: pausing) { work in
            Button("Pause", role: .destructive) { pause(work) }
        } message: { _ in Text("It takes on no new work until you continue it. Work that a provider already accepted can't be taken back.") }
        .loads(loader) { business in
            async let week = organization.can(.readReports) ? business.week() : nil
            async let feed = business.feed()
            async let automations = organization.can(.readAutomations) ? business.automations() : []
            async let plans = organization.can(.readLaunches) ? business.launchPlans() : []
            let open = try await plans
            let shop = open.first(where: \.showsAStore)
            return try await Live(week: week, notices: feed.notifications, automations: automations, plans: open, shop: shop == nil ? nil : business.store(for: shop!.id))
        }
    }

    @ViewBuilder private func content(_ live: Live) -> some View {
        if let sales = live.week?.sales { SalesCard(sales: sales) } else { working(live.working.count) }
        if inbox.needsYou > 0 { needsYou(live) }
        if let shop = live.shop {
            Button { router.push(.store(shop.launchPlanId)) } label: { StoreCard(shop: shop) }
                .buttonStyle(.plain).accessibilityLabel("See the \(shop.name) store preview").accessibilityIdentifier("store")
        }
        if inbox.problems > 0 {
            Button { router.show(.problems) } label: {
                Card(tone: .attentionSoft) { AttentionRow(title: "\(inbox.problems) \(inbox.problems == 1 ? "problem" : "problems") to look at", text: "Gluons stopped rather than guess.") }
            }
            .buttonStyle(.plain)
        }
        Outcome(change: change)
        if live.working.isEmpty {
            Card { EmptyNote(title: "No work running", text: live.notStarted > 0 ? "Your automations are set up and paused. Start one with a trial that sends nothing." : "Automations and launch plans appear here once they start.", symbol: "moon.zzz") }
        } else { running(live) }
    }

    private func working(_ count: Int) -> some View {
        Card {
            VStack(alignment: .leading, spacing: 2) {
                Text("This week").font(.callout).foregroundStyle(Color.ink2)
                Text(count.formatted()).font(.system(.largeTitle, weight: .bold)).monospacedDigit()
                Text("\(count == 1 ? "automation" : "automations") at work. Sales appear with your first order.").font(.callout).foregroundStyle(Color.ink2)
            }
            .accessibilityElement(children: .combine)
        }
    }

    private func needsYou(_ live: Live) -> some View {
        let first = inbox.waiting.first?.title ?? live.notices.first(where: \.needsYou)?.title ?? "Something needs you"
        return Button { router.show(inbox.waiting.isEmpty ? .feed : .approvals) } label: {
            Card(tone: .attentionSoft) { AttentionRow(title: first, text: inbox.needsYou == 1 ? "Needs you" : "\(inbox.needsYou) things need you") }
        }
        .buttonStyle(.plain).accessibilityIdentifier("needs-you")
    }

    private func running(_ live: Live) -> some View {
        Card {
            Text("Running now").font(.callout.weight(.medium)).foregroundStyle(Color.ink2).accessibilityAddTraits(.isHeader)
            ForEach(live.working) { item in
                if item.id != live.working.first?.id { Divider() }
                HStack(spacing: 12) {
                    Tile(symbol: item.symbol)
                    Button { if case .automation(let automation) = item { router.push(.automation(automation.id)) } } label: {
                        VStack(alignment: .leading, spacing: 2) {
                            Text(item.name).fontWeight(.semibold).multilineTextAlignment(.leading)
                            Text(item.status).font(.callout).foregroundStyle(Color.ink2).multilineTextAlignment(.leading)
                        }
                        .frame(maxWidth: .infinity, alignment: .leading).contentShape(.rect)
                    }
                    .buttonStyle(.plain)
                    if canPause(item) { Button("Pause") { pausing = item }.buttonStyle(.secondary).disabled(change.isBusy).accessibilityLabel("Pause \(item.name)") }
                }
            }
            if live.notStarted > 0 {
                Divider()
                Button { router.show(.automations) } label: {
                    HStack {
                        Text("\(live.notStarted) more \(live.notStarted == 1 ? "is" : "are") paused until you approve").font(.callout).multilineTextAlignment(.leading)
                        Spacer()
                        Image(systemName: "chevron.forward").font(.caption.weight(.semibold)).accessibilityHidden(true)
                    }
                    .foregroundStyle(Color.ink2).contentShape(.rect)
                }
                .buttonStyle(.plain)
            }
        }
    }

    private func canPause(_ work: Work) -> Bool {
        switch work {
        case .automation(let item): organization.can(.controlTasks) && item.canPause
        case .plan: organization.can(.writeLaunches)
        }
    }

    private func pause(_ work: Work) {
        Task { await change.report(model: model) {
            guard let business = model.business else { return nil }
            let said = switch work {
            case .automation(let item): try await business.pause(item)
            case .plan(let item): try await business.pause(item)
            }
            model.changed()
            return "\(work.name) paused. \(said.disclosure ?? "")"
        } }
    }
}

/// This week's sales as the server added them up, with a bar for each day.
struct SalesCard: View {
    let sales: Sales
    @ScaledMetric(relativeTo: .largeTitle) private var size: CGFloat = 50

    var body: some View {
        let days = sales.days()
        Card {
            VStack(alignment: .leading, spacing: 4) {
                Flow(endsAtEdge: sales.sample) {
                    Text("Sales this week").font(.callout.weight(.medium)).foregroundStyle(Color.ink2)
                    if sales.sample { Badge("Demo data") }
                }
                Text(Words.money(sales.total, currency: sales.currency)).font(.system(size: size, weight: .bold)).tracking(-1.2).monospacedDigit()
                    .lineLimit(1).minimumScaleFactor(0.5).contentTransition(.numericText())
                Text("\(sales.orders) \(sales.orders == 1 ? "order" : "orders")").font(.callout).foregroundStyle(Color.ink2)
            }
            .accessibilityElement(children: .combine)
            if let peak = days.map(\.amount).max(), peak > 0 { bars(days, peak: peak) }
        }
    }

    private func bars(_ days: [Sales.Day], peak: Decimal) -> some View {
        HStack(alignment: .bottom, spacing: 8) {
            ForEach(days) { day in
                let share = CGFloat(truncating: (day.amount / peak) as NSDecimalNumber), isToday = day.id == days.last?.id
                VStack(spacing: 6) {
                    RoundedRectangle(cornerRadius: 6).fill(isToday ? Color.action : Color.action.opacity(0.24)).frame(height: max(day.amount > 0 ? 7 : 3, 74 * share))
                    Text(day.date, format: Date.FormatStyle(timeZone: .gmt).weekday(.narrow)).font(.caption.weight(isToday ? .bold : .regular)).foregroundStyle(isToday ? Color.ink : Color.ink2)
                }
                .frame(maxWidth: .infinity)
            }
        }
        .frame(minHeight: 96, alignment: .bottom).padding(.top, 4)
        .accessibilityElement().accessibilityAddTraits(.isStaticText).accessibilityLabel("Sales each day, oldest first: \(days.map { Words.money($0.amount, currency: sales.currency) }.joined(separator: ", "))")
    }
}

/// Amber means a person is needed. The whole card opens what it is about.
struct AttentionRow: View {
    let title: String
    let text: String

    var body: some View {
        HStack(spacing: 12) {
            VStack(alignment: .leading, spacing: 2) {
                Text(title).fontWeight(.semibold).foregroundStyle(Color.ink).multilineTextAlignment(.leading)
                Text(text).font(.callout).foregroundStyle(Color.attention).multilineTextAlignment(.leading)
            }
            Spacer(minLength: 8)
            Image(systemName: "chevron.forward").foregroundStyle(Color.attention).accessibilityHidden(true)
        }
    }
}

/// Blocks every new outside action for the business. It asks first, because it stops good work too.
struct StopEverythingButton: View {
    @Environment(AppModel.self) private var model
    let organization: Organization
    @State private var isAsking = false
    @State private var change = Change()

    var body: some View {
        Button { isAsking = true } label: { Label("Emergency stop", systemImage: "hand.raised") }
            .help("Block every new external action for this business").disabled(change.isBusy).accessibilityIdentifier("emergency-stop")
            .confirmationDialog("Stop everything new in \(organization.name)?", isPresented: $isAsking, titleVisibility: .visible) {
                Button("Turn on emergency stop", role: .destructive) { Task { await change.run(model: model) {
                    guard let business = model.business else { return }
                    try await business.setEmergencyStop(true)
                    await model.refresh()
                } } }
            } message: { Text("No automation can send, order or spend until you release it. What a provider already accepted can't be taken back.") }
            .alert("The stop is not on", isPresented: Binding(get: { change.error != nil }, set: { if !$0 { change.error = nil } })) { Button("OK") {} } message: { Text(change.error ?? "") }
    }
}
