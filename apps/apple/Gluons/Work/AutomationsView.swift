import GluonsKit
import SwiftUI

struct AutomationsView: View {
    @Environment(Router.self) private var router
    @State private var loader = Loader<[Automation]>()

    var body: some View {
        Page {
            PageIntro("What Gluons does for you, and what each one has done.")
            if let automations = loader.value {
                if automations.isEmpty { Card { EmptyNote(title: "No automations yet", text: "You set them up and sign what they may do in Gluons Web.", symbol: "gearshape.2") } }
                let ended = automations.filter(\.hasEnded)
                ForEach(automations.filter { !$0.hasEnded }) { row($0) }
                if !ended.isEmpty {
                    Text("Ended").font(.headline).accessibilityAddTraits(.isHeader)
                    ForEach(ended) { row($0) }
                }
                WebLink("Set up an automation", path: "/automations").buttonStyle(.secondary)
            }
        }
        .pageTitle("Automations")
        .loads(loader) { try await $0.automations() }
    }

    private func row(_ automation: Automation) -> some View {
        Button { router.push(.automation(automation.id)) } label: { Card { AutomationRow(automation: automation) } }.buttonStyle(.plain).accessibilityIdentifier("automation-\(automation.id)")
    }
}

struct AutomationRow: View {
    let automation: Automation

    var body: some View {
        HStack {
            VStack(alignment: .leading, spacing: 4) {
                Text(automation.name).fontWeight(.semibold)
                StatusBadge(status: automation.status)
            }
            Spacer()
            Image(systemName: "chevron.forward").foregroundStyle(Color.ink2).accessibilityHidden(true)
        }
        .contentShape(.rect)
    }
}

struct StatusBadge: View {
    let status: String

    var body: some View {
        let words = Self.words(status)
        switch status {
        case "active", "running": Badge(words, tone: .action, symbol: "circle.fill")
        case "completed": Badge(words, tone: .action, symbol: "checkmark")
        case "paused": Badge(words, symbol: "pause.fill")
        case "waiting_approval": Badge(words, tone: .attention, symbol: "hand.point.up.left.fill")
        case "waiting_external": Badge(words, symbol: "clock")
        case "reconciliation_required": Badge(words, tone: .attention, symbol: "questionmark.circle")
        case "failed", "failed_terminal": Badge(words, tone: .danger, symbol: "xmark")
        default: Badge(words)
        }
    }

    static func words(_ status: String) -> String {
        switch status {
        case "active", "running": "Running"
        case "completed": "Finished"
        case "trial_shadow": "Trial, nothing sent"
        case "trial_replay": "Trial on past work"
        case "waiting_approval": "Waiting for approval"
        case "waiting_external": "Waiting for a reply"
        case "reconciliation_required": "Needs checking"
        case "failed", "failed_terminal": "Stopped with a problem"
        default: Words.sentence(Words.human(status))
        }
    }
}

struct AutomationView: View {
    @Environment(AppModel.self) private var model
    @Environment(Router.self) private var router
    let id: String
    @State private var loader = Loader<Detail>()
    @State private var change = Change()
    @State private var asksToPause = false
    @State private var asksToEnd = false

    struct Detail { let automation: Automation; let runs: [Run]; let evidence: Evidence }

    var body: some View {
        Page {
            if let detail = loader.value { content(detail) }
        }
        .pageTitle(loader.value?.automation.name ?? "Automation")
        #if os(iOS)
        .navigationBarTitleDisplayMode(.inline)
        #endif
        .loads(loader, key: id) { business in
            async let automation = business.automation(id)
            async let runs = business.runs(of: id)
            async let evidence = business.evidence(of: id)
            return try await Detail(automation: automation, runs: runs, evidence: evidence)
        }
    }

    @ViewBuilder private func content(_ detail: Detail) -> some View {
        let automation = detail.automation
        Card {
            Flow { StatusBadge(status: automation.status); if let mode = automation.mode { Badge(Words.sentence(Words.human(mode))) } }
            Text(automation.name).font(.title2.weight(.bold)).accessibilityAddTraits(.isHeader)
            VStack(alignment: .leading, spacing: 4) {
                if let budget = Words.dollars(automation.monthlyBudgetUsd) { Text("Monthly budget \(budget)") }
                Text("\(detail.evidence.verifiedCount) \(detail.evidence.verifiedCount == 1 ? "write" : "writes") confirmed at the provider")
                if let counts = automation.runCounts, !counts.isEmpty { Text(counts.sorted { $0.key < $1.key }.map { "\($0.value) \(StatusBadge.words($0.key).lowercased())" }.joined(separator: " · ")) }
            }
            .font(.callout).foregroundStyle(Color.ink2)
            if model.organization?.can(.controlTasks) == true {
                Flow {
                    if automation.canPause { Button("Stop new work") { asksToPause = true }.buttonStyle(.secondary) }
                    if automation.canResume { Button("Continue") { control { try await $0.resume(automation) } said: { "It is running again. \($0)" } }.buttonStyle(.primary) }
                    if !automation.hasEnded, automation.status != "cancel_requested" { Button("End for good") { asksToEnd = true }.buttonStyle(.destructive) }
                }
                .disabled(change.isBusy)
            }
            Outcome(change: change)
            WebLink("Rules and budget", path: "/tasks/\(automation.id)/policy").buttonStyle(.borderless)
        }
        .confirmationDialog("Stop new work in \(automation.name)?", isPresented: $asksToPause, titleVisibility: .visible) {
            Button("Stop new work", role: .destructive) { control { try await $0.pause(automation) } said: { "Paused. \($0)" } }
        } message: { Text("Work that a provider already accepted can't be taken back. You can continue later.") }
        .confirmationDialog("End \(automation.name) for good?", isPresented: $asksToEnd, titleVisibility: .visible) {
            Button("End for good", role: .destructive) { control { try await $0.cancel(automation) } said: { "Ending. \($0)" } }
        } message: { Text("It can't be started again. Its history and receipts stay.") }

        if let waiting = automation.pendingApprovals, !waiting.isEmpty {
            Text("Waiting for you").font(.headline).accessibilityAddTraits(.isHeader)
            ForEach(waiting) { item in Button { router.push(.approval(item.id)) } label: { Card(tone: .attentionSoft) { HStack { Text(item.title).fontWeight(.medium); Spacer(); Image(systemName: "chevron.forward").accessibilityHidden(true) } } }.buttonStyle(.plain) }
        }
        Text("Work").font(.headline).accessibilityAddTraits(.isHeader)
        if detail.runs.isEmpty { Card { Text("Nothing has run yet.").foregroundStyle(Color.ink2) } }
        ForEach(detail.runs) { run in
            Button { router.push(.run(run.id)) } label: { Card { HStack {
                VStack(alignment: .leading, spacing: 4) {
                    Flow { StatusBadge(status: run.status); if let place = Words.place(run.environment) { Badge(place) } }
                    Text(Words.when(run.createdAt)).font(.callout).foregroundStyle(Color.ink2)
                }
                Spacer()
                Image(systemName: "chevron.forward").foregroundStyle(Color.ink2).accessibilityHidden(true)
            } } }
            .buttonStyle(.plain)
        }
    }

    private func control(_ work: @escaping (BusinessAPI) async throws -> Disclosure, said: @escaping (String) -> String) {
        Task { await change.report(model: model) {
            guard let business = model.business else { return nil }
            let result = try await work(business)
            model.changed()
            return said(result.disclosure ?? "")
        } }
    }
}

/// One piece of work: what happened, why it stopped if it did, and proof of each write.
struct RunView: View {
    @Environment(AppModel.self) private var model
    @Environment(Router.self) private var router
    @Environment(\.openURL) private var openURL
    let id: String
    @State private var loader = Loader<Detail>()

    struct Detail { let run: Run; let diagnosis: Diagnosis? }

    var body: some View {
        Page {
            if let detail = loader.value { content(detail) }
        }
        .pageTitle("Work")
        #if os(iOS)
        .navigationBarTitleDisplayMode(.inline)
        #endif
        .loads(loader, key: id) { business in
            let run = try await business.run(id)
            // Finished work has nothing to explain.
            return Detail(run: run, diagnosis: run.status == "completed" ? nil : try await business.diagnosis(of: id))
        }
    }

    @ViewBuilder private func content(_ detail: Detail) -> some View {
        let run = detail.run
        Card {
            Flow { StatusBadge(status: run.status); if let place = Words.place(run.environment) { Badge(place) }; if run.mode == "shadow" || run.mode == "replay" { Badge("Practice, nothing sent") } }
            VStack(alignment: .leading, spacing: 4) {
                Text("Started \(Words.when(run.startedAt ?? run.createdAt))")
                if let finished = run.finishedAt { Text("Ended \(Words.when(finished))") }
                if let cost = Words.dollars(run.costUsd) { Text("Cost to run \(cost)") }
            }
            .font(.callout).foregroundStyle(Color.ink2)
        }
        if let explanation = detail.diagnosis?.explanation {
            Card(tone: explanation.continuesByItself == true ? .surface : .attentionSoft) {
                Text(explanation.whatHappened).fontWeight(.semibold).fixedSize(horizontal: false, vertical: true)
                Text(explanation.whatToDo).font(.callout).fixedSize(horizontal: false, vertical: true)
                if let destination = explanation.link.flatMap(Destination.init(path:)), destination != .run(id: id) {
                    Button("Go there") { if let path = router.go(to: destination) { openURL(model.configuration.webPage(path)) } }.buttonStyle(.secondary)
                }
            }
        }
        if let receipts = run.receipts, !receipts.isEmpty {
            Text("Receipts").font(.headline).accessibilityAddTraits(.isHeader)
            ForEach(receipts) { ReceiptCard(receipt: $0) }
        }
        if let events = run.events, !events.isEmpty {
            Text("What happened").font(.headline).accessibilityAddTraits(.isHeader)
            Card {
                ForEach(events) { event in
                    HStack(alignment: .firstTextBaseline) {
                        Text(Words.event(event)).font(.callout)
                        Spacer()
                        Text(event.at, format: .dateTime.month(.abbreviated).day().hour().minute()).font(.caption).foregroundStyle(Color.ink2).fixedSize()
                    }
                    .accessibilityElement(children: .combine)
                }
            }
        }
    }
}

struct ReceiptCard: View {
    let receipt: Receipt

    var body: some View {
        let summary = ReceiptSummary(receipt)
        Card {
            Flow(endsAtEdge: receipt.amount != nil) {
                switch summary.tone {
                case .confirmed: Badge(summary.state, tone: .action, symbol: "checkmark.seal.fill")
                case .attention: Badge(summary.state, tone: .attention, symbol: "questionmark.circle")
                case .refused: Badge(summary.state, tone: .danger, symbol: "xmark")
                case .neutral: Badge(summary.state)
                }
                if let place = Words.place(receipt.environment) { Badge(place) }
                if let amount = receipt.amount { Text(amount).fontWeight(.semibold).monospacedDigit() }
            }
            Text(Words.action(receipt.action)).fontWeight(.semibold)
            Text(summary.explanation).font(.callout).foregroundStyle(Color.ink2).fixedSize(horizontal: false, vertical: true)
            if receipt.irreversible == true { Text("This can't be undone.").font(.caption).foregroundStyle(Color.ink2) }
            if let number = receipt.providerObjectId { LabeledContent("Record number") { Text(verbatim: number).foregroundStyle(Color.ink2).copyableByPointer() }.font(.callout) }
            let facts = Facts.read(receipt.readback)
            if !facts.isEmpty { Fold("What \(Words.system(receipt.provider)) has on record") { FactsView(facts: facts).padding(.top, 8) }.font(.callout) }
        }
    }
}
