import GluonsKit
import SwiftUI

struct ApprovalsView: View {
    @Environment(Router.self) private var router
    @State private var status = ApprovalStatus.pending
    @State private var loader = Loader<Listing>()

    struct Listing { let status: ApprovalStatus; let approvals: [Approval] }

    var body: some View {
        Page {
            PageIntro("You have the final say. See exactly what will happen, then approve it or say no.")
            Picker("Show", selection: $status) { ForEach(ApprovalStatus.allCases, id: \.self) { Text($0 == .pending ? "Waiting" : Words.sentence($0.rawValue)).tag($0) } }
                .choiceStyle()
            // The last list belongs to the last filter, so it is not shown under a new one.
            if let listing = loader.value, listing.status == status {
                if listing.approvals.isEmpty {
                    Card { EmptyNote(title: status == .pending ? "Nothing waiting on you." : "Nothing here", text: status == .pending ? "Gluons asks here before anything you want to decide yourself." : "No \(status.rawValue) requests yet.", symbol: "checkmark.seal") }
                }
                ForEach(listing.approvals) { approval in
                    Button { router.push(.approval(approval.id)) } label: { Card { ApprovalRow(approval: approval) } }.buttonStyle(.plain).accessibilityIdentifier("approval-\(approval.id)")
                }
            } else if loader.value != nil { ProgressView().frame(maxWidth: .infinity).padding(40) }
        }
        .pageTitle("Approvals")
        .loads(loader, key: status.rawValue) { [status] in Listing(status: status, approvals: try await $0.approvals(status)) }
    }
}

struct ApprovalRow: View {
    let approval: Approval

    var body: some View {
        HStack(alignment: .top) {
            VStack(alignment: .leading, spacing: 4) {
                Text(approval.title).fontWeight(.semibold).multilineTextAlignment(.leading)
                Text(approval.summary).font(.callout).foregroundStyle(Color.ink2).multilineTextAlignment(.leading).fixedSize(horizontal: false, vertical: true)
                Flow {
                    if let amount = approval.amount { Text(amount).font(.callout.weight(.semibold)).monospacedDigit() }
                    if let place = Words.place(approval.environment) { Badge(place) }
                    if approval.isPending { Text("Expires \(approval.expiresAt, format: .relative(presentation: .named))").font(.caption).foregroundStyle(Color.ink2) }
                }
            }
            Spacer(minLength: 8)
            Image(systemName: "chevron.forward").foregroundStyle(Color.ink2).accessibilityHidden(true)
        }
    }
}

/// One decision, with the exact record it covers.
struct ApprovalView: View {
    @Environment(AppModel.self) private var model
    @Environment(Router.self) private var router
    let id: String
    @State private var loader = Loader<Detail>()
    @State private var change = Change()
    @State private var note = ""
    @State private var asksToApprove = false
    @State private var asksToDeny = false

    struct Detail { let approval: Approval; let order: OrderReview? }

    private var canDecide: Bool { model.organization?.can(.decideApprovals) == true }

    var body: some View {
        Page {
            if let detail = loader.value {
                header(detail.approval)
                if let order = detail.order, detail.approval.isPending { OrderReviewView(approval: detail.approval, order: order, canDecide: canDecide) } else {
                    record(detail.approval)
                    if detail.approval.isPending { decision(detail.approval) }
                }
                Outcome(change: change)
                history(detail.approval)
            }
        }
        .pageTitle("Approval")
        #if os(iOS)
        .navigationBarTitleDisplayMode(.inline)
        #endif
        .loads(loader, key: id) { business in
            let approval = try await business.approval(id)
            return Detail(approval: approval, order: approval.kind == "review" ? try await business.orderReview(for: id) : nil)
        }
    }

    private func header(_ approval: Approval) -> some View {
        Card {
            Flow {
                if approval.isPending { Badge("Needs you", tone: .attention, symbol: "hand.point.up.left.fill") } else { Badge(Words.sentence(Words.human(approval.status)), tone: approval.status == "approved" ? .action : .ink2) }
                if let place = Words.place(approval.environment) { Badge(place) }
            }
            Text(approval.title).font(.title2.weight(.bold)).fixedSize(horizontal: false, vertical: true).accessibilityAddTraits(.isHeader)
            Text(approval.summary).foregroundStyle(Color.ink2).fixedSize(horizontal: false, vertical: true)
            if let amount = approval.amount {
                VStack(alignment: .leading, spacing: 0) {
                    Text("Amount").font(.callout).foregroundStyle(Color.ink2)
                    Text(amount).font(.title.weight(.bold)).monospacedDigit()
                }
                .accessibilityElement(children: .combine).accessibilityAddTraits(.isStaticText)
            }
            VStack(alignment: .leading, spacing: 4) {
                // A question for a person has no outside action to name.
                if approval.kind != "review" { Text("\(Words.action(approval.action)) in \(approval.externalSystem.map { Words.system($0) } ?? "Gluons")") }
                if approval.isPending { Text("Decide by \(Words.when(approval.expiresAt)).") }
                if approval.requiredApprovals > 1 { Text("\(approval.requiredApprovals) people must approve.") }
                if let cost = Words.dollars(approval.estimatedCostUsd), Decimal(string: approval.estimatedCostUsd ?? "") != 0 { Text("Costs about \(cost) to run.") }
            }
            .font(.callout).foregroundStyle(Color.ink2)
        }
    }

    @ViewBuilder private func record(_ approval: Approval) -> some View {
        let isChange = approval.recordsBefore?.object?.isEmpty == false
        Card {
            Text(isChange ? "What changes" : "What will be sent").font(.headline).accessibilityAddTraits(.isHeader)
            if isChange { ChangesView(changes: Facts.changes(from: approval.recordsBefore, to: approval.recordsAfterPreview, currency: approval.currency)) }
            else {
                let facts = Facts.read(approval.recordsAfterPreview, currency: approval.currency)
                // A record this app can't lay out is still shown, as it is stored.
                if facts.isEmpty { Text(approval.recordsAfterPreview?.prettyPrinted ?? "There is no record to show. Open it in Gluons Web before you decide.").font(.callout) } else { FactsView(facts: facts) }
            }
        }
        let sources = Facts.read(approval.sourceEvidence, currency: approval.currency)
        if !sources.isEmpty { Card { Fold("Where this came from") { FactsView(facts: sources).padding(.top, 8) } } }
        Card { Fold("The exact record") { ScrollView(.horizontal) { Text(verbatim: approval.record.prettyPrinted).font(.caption.monospaced()).textSelection(.enabled).padding(.top, 8) } } }
    }

    @ViewBuilder private func decision(_ approval: Approval) -> some View {
        if canDecide {
            Card {
                Text("Nothing is sent until you approve, and only this exact record can be sent.").font(.callout).foregroundStyle(Color.ink2)
                TextField("Note", text: $note, prompt: Text("Optional, kept with your decision"), axis: .vertical).textFieldStyle(.roundedBorder).lineLimit(1...4).accessibilityLabel("Note").accessibilityIdentifier("note")
                ViewThatFits(in: .horizontal) {
                    HStack { buttons }
                    VStack { buttons }
                }
                .disabled(change.isBusy || approval.expiresAt < .now)
                if approval.expiresAt < .now { Text("This request has expired. Gluons asks again if it is still needed.").font(.callout).foregroundStyle(Color.attention) }
            }
            // A thumb resting on the screen must never send money.
            .confirmationDialog("Approve “\(approval.title)”?", isPresented: $asksToApprove, titleVisibility: .visible) { Button("Approve\(approval.amount.map { " \($0)" } ?? "")") { decide(approval, approve: true) } }
                message: { Text(Words.place(approval.environment).map { "It goes to: \($0)." } ?? "Work continues right away.") }
            .confirmationDialog("Deny “\(approval.title)”?", isPresented: $asksToDeny, titleVisibility: .visible) { Button("Deny", role: .destructive) { decide(approval, approve: false) } } message: { Text("Nothing will be sent.") }
        } else { Text("Your role can see this request but not decide it.").font(.callout).foregroundStyle(Color.ink2) }
    }

    @ViewBuilder private var buttons: some View {
        Button("Deny") { asksToDeny = true }.buttonStyle(SecondaryButton(wide: true, tone: .danger)).accessibilityIdentifier("deny")
        Button("Approve") { asksToApprove = true }.buttonStyle(.primaryWide).accessibilityIdentifier("approve")
    }

    @ViewBuilder private func history(_ approval: Approval) -> some View {
        if let decisions = approval.decisions, !decisions.isEmpty {
            Card {
                Text("Decisions").font(.headline).accessibilityAddTraits(.isHeader)
                ForEach(Array(decisions.enumerated()), id: \.offset) { _, item in
                    VStack(alignment: .leading, spacing: 2) {
                        Text("\(item.decision == "approve" ? "Approved" : "Denied") by \(item.role.map { Words.human($0) } ?? "someone")").fontWeight(.medium)
                        if let reason = item.reason, !reason.isEmpty { Text(verbatim: reason) }
                        Text(Words.when(item.decidedAt)).font(.caption).foregroundStyle(Color.ink2)
                    }
                    .font(.callout)
                }
            }
        }
        if let run = approval.runId { Button("See the work this belongs to") { router.push(.run(run)) }.buttonStyle(.secondary) }
    }

    private func decide(_ approval: Approval, approve: Bool) {
        Task { await change.report(model: model) {
            guard let business = model.business else { return nil }
            try await business.decide(approval, approve: approve, reason: note.trimmingCharacters(in: .whitespacesAndNewlines))
            model.changed()
            return approve ? "Approved: \(approval.title)" : "Denied: \(approval.title). Nothing was sent."
        } }
    }
}
