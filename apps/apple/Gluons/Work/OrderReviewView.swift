import GluonsKit
import SwiftUI

/// An order Gluons would not guess at, beside the customer's own words.
struct OrderReviewView: View {
    @Environment(AppModel.self) private var model
    let approval: Approval
    let order: OrderReview
    let canDecide: Bool
    @State private var draft: OrderDraft
    @State private var change = Change()
    @State private var asksToStop = false

    init(approval: Approval, order: OrderReview, canDecide: Bool) {
        self.approval = approval
        self.order = order
        self.canDecide = canDecide
        _draft = State(initialValue: OrderDraft(order))
    }

    var body: some View {
        Card {
            Text("What the customer wrote").font(.headline).accessibilityAddTraits(.isHeader)
            VStack(alignment: .leading, spacing: 2) {
                if let customer = order.customer { Text(verbatim: customer).fontWeight(.medium) }
                if let subject = order.subject, !subject.isEmpty { Text(verbatim: subject).foregroundStyle(Color.ink2) }
            }
            .font(.callout)
            QuotedText(text: order.message)
        }
        if order.duplicate {
            Card(tone: .attentionSoft) { Label("This matches an order you already have. Stop it here, or enter it by hand if the customer wants it twice.", systemImage: "doc.on.doc").foregroundStyle(Color.attention).font(.callout) }
        }
        Card {
            Text("What goes on the order").font(.headline).accessibilityAddTraits(.isHeader)
            ForEach($draft.lines) { $line in
                if line.id != draft.lines.first?.id { Divider() }
                editor($line)
            }
            Divider()
            delivery
        }
        .disabled(!canDecide || order.duplicate)
        if canDecide {
            Card {
                Text("Gluons checks this again, then asks you to approve the finished order. Nothing is written yet.").font(.callout).foregroundStyle(Color.ink2)
                ViewThatFits(in: .horizontal) {
                    HStack { buttons }
                    VStack { buttons }
                }
                .disabled(change.isBusy)
                Outcome(change: change)
            }
            .confirmationDialog("Stop this order?", isPresented: $asksToStop, titleVisibility: .visible) { Button("Stop this order", role: .destructive) { decide(approve: false) } } message: { Text("Nothing is written. The customer isn't told.") }
        } else { Text("Your role can see this request but not decide it.").font(.callout).foregroundStyle(Color.ink2) }
    }

    @ViewBuilder private var buttons: some View {
        Button("Stop this order") { asksToStop = true }.buttonStyle(SecondaryButton(wide: true, tone: .danger))
        if !order.duplicate {
            Button(draft.wasReadCleanly ? "It was read correctly" : "Use these corrections") { decide(approve: true) }.buttonStyle(.primaryWide).disabled(!draft.isComplete).accessibilityIdentifier("use-corrections")
        }
    }

    private func editor(_ line: Binding<OrderDraft.Line>) -> some View {
        let item = line.wrappedValue
        return VStack(alignment: .leading, spacing: 8) {
            if !item.raw.isEmpty { Text(verbatim: "“\(item.raw)”").font(.callout).italic() }
            ForEach(item.problems, id: \.self) { Label(Words.lineProblem($0), systemImage: "exclamationmark.circle").font(.callout).foregroundStyle(Color.attention) }
            Picker("Product", selection: line.sku) {
                Text("Choose a product").tag("")
                ForEach(draft.choices(for: item)) { Text(verbatim: "\($0.name) (\($0.sku))").tag($0.sku) }
            }
            .accessibilityIdentifier("product-\(item.id)")
            LabeledContent("Quantity") {
                TextField("Quantity", text: line.quantity, prompt: Text("1")).accessibilityLabel("Quantity").textFieldStyle(.roundedBorder).multilineTextAlignment(.trailing).frame(maxWidth: 120).monospacedDigit()
                    #if os(iOS)
                    .keyboardType(.numberPad)
                    #endif
                    .accessibilityIdentifier("quantity-\(item.id)")
            }
            if !item.quantity.isEmpty, item.count == nil { Text("Use a whole number from 1 to 1,000,000.").font(.caption).foregroundStyle(Color.danger) }
        }
    }

    @ViewBuilder private var delivery: some View {
        let day = Binding(get: { draft.deliveryDate.flatMap(Facts.day) ?? .now }, set: { draft.deliveryDate = Facts.dayText($0) })
        Toggle("The customer gave a delivery day", isOn: Binding(get: { draft.deliveryDate != nil }, set: { draft.deliveryDate = $0 ? order.deliveryDate ?? Facts.dayText(.now) : nil }))
            // The server keeps the day it read unless it gets another one, so it can be corrected here but not removed.
            .disabled(order.deliveryDate != nil)
        if draft.deliveryDate != nil {
            DatePicker("Delivery day", selection: day, displayedComponents: .date)
        }
        Text("Leave it off if the customer gave none. You see the day again before anything is written.").font(.caption).foregroundStyle(Color.ink2)
    }

    private func decide(approve: Bool) {
        Task { await change.report(model: model) {
            guard let business = model.business else { return nil }
            try await business.decide(approval, approve: approve, resolution: approve ? draft.resolution : nil)
            model.changed()
            return approve ? "Thanks. Gluons is checking the order again." : "Stopped. Nothing was written."
        } }
    }
}
