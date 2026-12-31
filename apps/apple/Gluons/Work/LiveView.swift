import GluonsKit
import SwiftUI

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
        var connected: Int
        var isDemo: Bool
    }

    enum Work: Identifiable {
        case automation(Automation), plan(LaunchPlan)
        var id: String { switch self { case .automation(let item): item.id; case .plan(let item): item.id } }
        var name: String { switch self { case .automation(let item): item.name; case .plan(let item): item.goal } }
    }

    var body: some View {
        Page {
            PageIntro("See what's running and stop new work when you need to.")
            if let live = loader.value { content(live) }
        }
        .pageTitle("Live")
        .toolbar { if !isWide, organization.can(.emergencyStop), !organization.isStopped { StopEverythingButton(organization: organization) } }
        .confirmationDialog("Stop new work in \(pausing?.name ?? "")?", isPresented: Binding(get: { pausing != nil }, set: { if !$0 { pausing = nil } }), titleVisibility: .visible, presenting: pausing) { work in
            Button("Stop new work", role: .destructive) { pause(work) }
        } message: { _ in Text("Work that a provider already accepted can't be taken back. You can continue later.") }
        .loads(loader) { business in
            async let week = organization.can(.readReports) ? business.week() : nil
            async let feed = business.feed()
            async let automations = organization.can(.readAutomations) ? business.automations() : []
            async let plans = organization.can(.readLaunches) ? business.launchPlans() : []
            async let connections = organization.can(.readConnections) ? business.connections() : []
            let linked = try await connections
            return try await Live(week: week, notices: feed.notifications, automations: automations.filter(\.isUnderWay), plans: plans.filter(\.isUnderWay),
                                  connected: linked.count(where: \.isConnected), isDemo: !linked.isEmpty && linked.allSatisfy { $0.environment == "simulator" })
        }
    }

    @ViewBuilder private func content(_ live: Live) -> some View {
        let working = live.automations.filter { !$0.isTrial }, trials = live.automations.filter(\.isTrial)
        if inbox.needsYou > 0 { needsYou }
        summary(live)
        if inbox.problems > 0 {
            Button { router.show(.problems) } label: {
                Card(tone: .attentionSoft) {
                    row("\(inbox.problems) \(inbox.problems == 1 ? "problem" : "problems") to look at", "Gluons stopped rather than guess.", symbol: "exclamationmark.triangle.fill", tone: .attention)
                }
            }
            .buttonStyle(.plain)
        }
        Outcome(change: change)
        group("Automations", working.map(Work.automation))
        group("Trials", trials.map(Work.automation))
        group("Launch plans in progress", live.plans.map(Work.plan))
        if live.automations.isEmpty, live.plans.isEmpty {
            Card { EmptyNote(title: "No work running", text: "Set up an automation in Gluons Web. It shows here as soon as it starts.", symbol: "moon.zzz"); WebLink("Set up an automation", path: "/automations").frame(maxWidth: .infinity) }
        }
        if !live.notices.isEmpty {
            Text("Latest activity").font(.headline).accessibilityAddTraits(.isHeader)
            Card {
                ForEach(live.notices.prefix(4)) { notice in
                    if notice.id != live.notices.first?.id { Divider() }
                    HStack(alignment: .firstTextBaseline) {
                        VStack(alignment: .leading, spacing: 2) {
                            Text(notice.title).font(.callout.weight(.medium))
                            Text(Words.topic(notice.kind)).font(.caption).foregroundStyle(Color.ink2)
                        }
                        Spacer()
                        Text(Words.ago(notice.createdAt)).font(.caption).foregroundStyle(Color.ink2).fixedSize()
                    }
                    .accessibilityElement(children: .combine)
                }
            }
        }
    }

    private var needsYou: some View {
        Button { router.show(inbox.waiting.isEmpty ? .feed : .approvals) } label: {
            Card(tone: .attentionSoft) {
                row("\(inbox.needsYou) \(inbox.needsYou == 1 ? "thing needs" : "things need") you", inbox.waiting.first?.title ?? "Open your feed to see what.", symbol: "hand.point.up.left.fill", tone: .attention)
            }
        }
        .buttonStyle(.plain).accessibilityIdentifier("needs-you")
    }

    private func row(_ title: String, _ text: String, symbol: String, tone: Color) -> some View {
        HStack(spacing: 12) {
            Image(systemName: symbol).foregroundStyle(tone).accessibilityHidden(true)
            VStack(alignment: .leading, spacing: 2) {
                Text(title).fontWeight(.semibold).foregroundStyle(tone)
                Text(text).font(.callout).foregroundStyle(Color.ink2).lineLimit(4)
            }
            Spacer()
            Image(systemName: "chevron.forward").foregroundStyle(Color.ink2).accessibilityHidden(true)
        }
    }

    private func summary(_ live: Live) -> some View {
        VStack(alignment: .leading, spacing: 14) {
            Label(organization.isStopped ? "Paused · new actions blocked" : live.isDemo ? "Live · demo data and simulators" : "Live", systemImage: "circle.fill")
                .labelStyle(StatusLabel(color: organization.isStopped ? Color(light: 0xF0C26B, dark: 0xF0C26B) : .mint))
            if let week = live.week {
                HStack(alignment: .bottom) {
                    VStack(alignment: .leading, spacing: 0) {
                        Text("This week").font(.callout)
                        Text(week.denominators.runs.formatted()).font(.system(.largeTitle, design: .default, weight: .bold)).monospacedDigit()
                        Text("runs recorded by your automations").font(.callout)
                    }
                    .accessibilityElement(children: .combine)
                    Spacer()
                    Sparkline(values: week.days())
                }
            }
            ViewThatFits {
                HStack(spacing: 24) { figures(live) }
                VStack(alignment: .leading, spacing: 6) { figures(live) }
            }
        }
        .foregroundStyle(.white).padding(18).frame(maxWidth: .infinity, alignment: .leading).background(Color.brand, in: .rect(cornerRadius: 20))
    }

    @ViewBuilder private func figures(_ live: Live) -> some View {
        figure(live.automations.count + live.plans.count, "running")
        figure(inbox.needsYou, inbox.needsYou == 1 ? "needs you" : "need you")
        figure(live.connected, "connected")
    }

    private func figure(_ count: Int, _ name: String) -> some View {
        HStack(alignment: .firstTextBaseline, spacing: 5) {
            Text(count.formatted()).font(.title3.weight(.bold)).monospacedDigit()
            Text(name).font(.callout)
        }
        .accessibilityElement(children: .combine)
    }

    @ViewBuilder private func group(_ title: String, _ items: [Work]) -> some View {
        if !items.isEmpty {
            Text(title).font(.headline).accessibilityAddTraits(.isHeader)
            ForEach(items) { item in
                Card {
                    switch item {
                    case .automation(let automation):
                        Button { router.push(.automation(automation.id)) } label: { AutomationRow(automation: automation) }.buttonStyle(.plain)
                        if organization.can(.controlTasks), automation.canPause { stop(item) }
                    case .plan(let plan):
                        Text(plan.goal).fontWeight(.semibold)
                        Text(Words.sentence(Words.human(plan.stage.lowercased()))).font(.callout).foregroundStyle(Color.ink2)
                        if organization.can(.writeLaunches) { stop(item) }
                    }
                }
            }
        }
    }

    private func stop(_ item: Work) -> some View { Button("Stop new work") { pausing = item }.buttonStyle(.secondary).disabled(change.isBusy).accessibilityLabel("Stop new work in \(item.name)") }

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

private struct StatusLabel: LabelStyle {
    let color: Color
    func makeBody(configuration: Configuration) -> some View {
        HStack(spacing: 6) {
            configuration.icon.font(.system(size: 7)).foregroundStyle(color)
            configuration.title.font(.caption.weight(.semibold))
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
