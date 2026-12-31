import GluonsKit
import SwiftUI

struct ProblemsView: View {
    @Environment(AppModel.self) private var model
    @Environment(Router.self) private var router
    @State private var loader = Loader<Problems>()
    @State private var change = Change()
    @State private var asking: Question?

    struct Problems { let writes: [UnsettledAction]; let open: [Incident]; let resolved: [Incident] }

    /// Something a person has to say before it happens.
    struct Question: Identifiable {
        let id: String
        let title, prompt, button: String
        let least: Int
        let run: (BusinessAPI, String) async throws -> String
    }

    private var canAct: Bool { model.organization?.can(.controlTasks) == true }
    /// Only a check that found nothing, made here, unlocks sending again. The server enforces the same rule.
    @State private var notFound: Set<String> = []

    var body: some View {
        ScrollViewReader { scroller in
            Page {
                PageIntro("Where Gluons stopped rather than guess.")
                Outcome(change: change)
                if let problems = loader.value { content(problems) }
            }
            .onChange(of: loader.readAt) {
                guard let id = router.problem, loader.value != nil else { return }
                scroller.scrollTo(id, anchor: .top)
                router.problem = nil
            }
        }
        .pageTitle("Problems")
        .loads(loader) { business in
            async let writes = business.unsettled()
            async let open = business.incidents("open")
            async let resolved = business.incidents("resolved")
            return try await Problems(writes: writes, open: open, resolved: resolved)
        }
        .sheet(item: $asking) { question in NoteSheet(question: question) { note in
            asking = nil
            act { try await question.run($0, note) }
        } }
    }

    @ViewBuilder private func content(_ problems: Problems) -> some View {
        // A write with no clear answer already has its own card, with the ways to settle it.
        let open = problems.open.filter { incident in !(incident.kind == "reconciliation_required" && problems.writes.contains { $0.runId == incident.runId }) }
        if problems.writes.isEmpty, open.isEmpty { Card { EmptyNote(title: "No open problems", text: "If a write gets no clear answer or a job stops, it shows here.", symbol: "checkmark.circle") } }
        if !problems.writes.isEmpty {
            Text("Writes to check").font(.headline).accessibilityAddTraits(.isHeader)
            ForEach(problems.writes) { write($0) }
        }
        if !open.isEmpty {
            Text("Open").font(.headline).accessibilityAddTraits(.isHeader)
            ForEach(open) { incident($0).id($0.id) }
        }
        if !problems.resolved.isEmpty {
            Card { DisclosureGroup("Resolved (\(problems.resolved.count))") {
                ForEach(problems.resolved) { item in
                    VStack(alignment: .leading, spacing: 2) {
                        Text(item.summary).font(.callout)
                        Text(Words.when(item.createdAt)).font(.caption).foregroundStyle(Color.ink2)
                    }
                    .frame(maxWidth: .infinity, alignment: .leading).padding(.top, 8).id(item.id)
                }
            } }
        }
    }

    private func write(_ item: UnsettledAction) -> some View {
        Card(tone: .attentionSoft) {
            Flow(endsAtEdge: true) {
                Badge(item.status == "mismatch" ? "Doesn't match" : "No clear answer", tone: .attention, symbol: "questionmark.circle")
                if let place = Words.place(item.environment) { Badge(place) }
                Text(Words.ago(item.since)).font(.caption).foregroundStyle(Color.ink2)
            }
            Text(item.title).fontWeight(.semibold)
            Text(item.explanation).font(.callout).fixedSize(horizontal: false, vertical: true)
            if !item.differences.isEmpty { DisclosureGroup("What differs") { ForEach(Array(item.differences.enumerated()), id: \.offset) { _, difference in
                if let text = difference.string { Text(verbatim: text).frame(maxWidth: .infinity, alignment: .leading) } else { FactsView(facts: Facts.read(difference)).padding(.top, 6) }
            } }.font(.callout) }
            let approved = Facts.read(item.approved)
            if !approved.isEmpty { DisclosureGroup("What you approved") { FactsView(facts: approved).padding(.top, 6) }.font(.callout) }
            if canAct {
                Flow {
                    Button("Check now") { act { business in
                        let result = try await business.check(item)
                        if result.result == "not_found" { notFound.insert(item.id) } else { notFound.remove(item.id) }
                        return result.words
                    } }.buttonStyle(.primary).accessibilityIdentifier("check-now")
                    if notFound.contains(item.id) {
                        Button("Send again") { asking = Question(id: "again-\(item.id)", title: "Send it again?", prompt: "Why is it safe to send again?", button: "Send again", least: 3) { business, note in
                            try await business.sendAgain(item, note: note)
                            return "Sending it again. Gluons checks the result before it calls it done."
                        } }.buttonStyle(.secondary)
                    }
                    Button("Close with a note") { asking = Question(id: "close-\(item.id)", title: "Close without confirmation?", prompt: "What did you find in your account?", button: "Close it", least: 3) { business, note in
                        try await business.close(item, note: note)
                        return "Closed. The record says Gluons never confirmed it."
                    } }.buttonStyle(.secondary)
                }
                .disabled(change.isBusy)
            }
        }
    }

    private func incident(_ item: Incident) -> some View {
        Card {
            Flow(endsAtEdge: true) {
                Badge(Words.sentence(Words.human(item.kind == "dead_letter" ? "stopped job" : item.kind)), tone: .attention)
                Text(Words.ago(item.createdAt)).font(.caption).foregroundStyle(Color.ink2)
            }
            Text(item.summary).fixedSize(horizontal: false, vertical: true)
            Flow {
                if canAct {
                    if item.canRunAgain { Button("Run it again") { act { try await $0.runAgain(item); return "It is running again." } }.buttonStyle(.primary) }
                    Button("Mark resolved") { asking = Question(id: item.id, title: "Mark this resolved?", prompt: "What was done? (optional)", button: "Mark resolved", least: 0) { business, note in
                        try await business.resolve(item, note: note.isEmpty ? nil : note)
                        return "Marked resolved."
                    } }.buttonStyle(.secondary)
                }
                if let run = item.runId { Button("See the work") { router.push(.run(run)) }.buttonStyle(.secondary) }
            }
            .disabled(change.isBusy)
        }
    }

    private func act(_ work: @escaping (BusinessAPI) async throws -> String) {
        Task { await change.report(model: model) {
            guard let business = model.business else { return nil }
            let said = try await work(business)
            model.changed()
            return said
        } }
    }
}

private struct NoteSheet: View {
    @Environment(\.dismiss) private var dismiss
    let question: ProblemsView.Question
    let done: (String) -> Void
    @State private var note = ""
    @FocusState private var isFocused: Bool

    var body: some View {
        let text = note.trimmingCharacters(in: .whitespacesAndNewlines)
        NavigationStack {
            Form {
                Section { TextField(question.prompt, text: $note, axis: .vertical).lineLimit(3...8).focused($isFocused) } header: { Text(question.prompt) } footer: {
                    Text(text.count > 1000 ? "Keep it under 1,000 characters." : "Kept with the record.").foregroundStyle(text.count > 1000 ? Color.danger : Color.ink2)
                }
            }
            .formStyle(.grouped).navigationTitle(question.title)
            .toolbar {
                ToolbarItem(placement: .cancellationAction) { Button("Not now") { dismiss() } }
                ToolbarItem(placement: .confirmationAction) { Button(question.button) { done(text) }.disabled(text.count < question.least || text.count > 1000) }
            }
        }
        .onAppear { isFocused = true }
        .presentationDetents([.medium, .large])
        #if os(macOS)
        .frame(minWidth: 420, minHeight: 240)
        #endif
    }
}
