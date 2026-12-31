import GluonsKit
import SwiftUI

/// A record as labelled facts. Long values wrap; nothing is cut off, because someone is about to approve it.
struct FactsView: View {
    let facts: [Fact]

    var body: some View {
        VStack(alignment: .leading, spacing: 10) {
            ForEach(facts) { fact in
                if case .text(let text) = fact.value {
                    ViewThatFits(in: .horizontal) {
                        HStack(alignment: .firstTextBaseline, spacing: 16) {
                            Text(fact.label).foregroundStyle(Color.ink2)
                            Spacer(minLength: 0)
                            Text(text).multilineTextAlignment(.trailing).fixedSize()
                        }
                        VStack(alignment: .leading, spacing: 2) {
                            Text(fact.label).foregroundStyle(Color.ink2)
                            Text(text).fixedSize(horizontal: false, vertical: true)
                        }
                    }
                    .accessibilityElement(children: .combine)
                } else {
                    VStack(alignment: .leading, spacing: 6) {
                        Text(fact.label).foregroundStyle(Color.ink2)
                        FactValueView(value: fact.value)
                    }
                }
            }
        }
        .font(.callout).textSelection(.enabled)
    }
}

struct FactValueView: View {
    let value: Fact.Value

    var body: some View {
        switch value {
        case .text(let text): Text(text).fixedSize(horizontal: false, vertical: true)
        case .group(let facts): inset { FactsView(facts: facts) }
        case .groups(let groups): VStack(spacing: 8) { ForEach(Array(groups.enumerated()), id: \.offset) { _, facts in inset { FactsView(facts: facts) } } }
        case .table(let columns, let rows): FactTable(columns: columns, rows: rows)
        }
    }

    private func inset(@ViewBuilder _ content: () -> some View) -> some View {
        content().padding(10).frame(maxWidth: .infinity, alignment: .leading).background(Color.canvas, in: .rect(cornerRadius: 10))
    }
}

private struct FactTable: View {
    let columns: [String]
    let rows: [[String]]
    @Environment(\.dynamicTypeSize) private var typeSize

    var body: some View {
        // Columns stop working when text is very large, so each row becomes its own list.
        if typeSize.isAccessibilitySize {
            VStack(spacing: 8) {
                ForEach(Array(rows.enumerated()), id: \.offset) { _, row in
                    VStack(alignment: .leading, spacing: 4) {
                        ForEach(Array(zip(columns, row).enumerated()), id: \.offset) { _, cell in Text("\(cell.0): \(cell.1)") }
                    }
                    .padding(10).frame(maxWidth: .infinity, alignment: .leading).background(Color.canvas, in: .rect(cornerRadius: 10))
                }
            }
        } else {
            Grid(alignment: .leading, horizontalSpacing: 14, verticalSpacing: 8) {
                GridRow { ForEach(Array(columns.enumerated()), id: \.offset) { _, name in Text(name).font(.caption).foregroundStyle(Color.ink2) } }.accessibilityHidden(true)
                ForEach(Array(rows.enumerated()), id: \.offset) { _, row in
                    Divider().gridCellUnsizedAxes(.horizontal)
                    GridRow(alignment: .firstTextBaseline) {
                        ForEach(Array(row.enumerated()), id: \.offset) { at, text in
                            Text(text).fixedSize(horizontal: false, vertical: true).accessibilityLabel("\(columns[at]): \(text.isEmpty ? "none" : text)")
                        }
                    }
                }
            }
            .padding(10).frame(maxWidth: .infinity, alignment: .leading).background(Color.canvas, in: .rect(cornerRadius: 10))
        }
    }
}

/// Only what would be different, before and after.
struct ChangesView: View {
    let changes: [FactChange]

    var body: some View {
        VStack(alignment: .leading, spacing: 12) {
            ForEach(changes) { change in
                VStack(alignment: .leading, spacing: 4) {
                    Text(change.label).foregroundStyle(Color.ink2)
                    side("Now", change.before)
                    side("After", change.after)
                }
            }
        }
        .font(.callout).textSelection(.enabled)
    }

    private func side(_ name: String, _ value: Fact.Value?) -> some View {
        HStack(alignment: .firstTextBaseline, spacing: 10) {
            Text(name).font(.caption.weight(.semibold)).foregroundStyle(Color.ink2).frame(minWidth: 38, alignment: .leading)
            if let value { FactValueView(value: value) } else { Text("Nothing").foregroundStyle(Color.ink2) }
        }
    }
}

/// Text from outside the business, such as a customer's email. It is marked, shown as it came, and never turned into links.
struct QuotedText: View {
    let text: String

    var body: some View {
        Text(verbatim: text)
            .font(.callout).textSelection(.enabled).fixedSize(horizontal: false, vertical: true)
            .padding(.leading, 12).frame(maxWidth: .infinity, alignment: .leading)
            .overlay(alignment: .leading) { Capsule().fill(Color.line).frame(width: 3) }
    }
}

struct Sparkline: View {
    let values: [Int]

    var body: some View {
        let top = CGFloat(max(values.max() ?? 0, 1))
        HStack(alignment: .bottom, spacing: 4) {
            ForEach(Array(values.enumerated()), id: \.offset) { at, value in
                Capsule().fill(at == values.count - 1 ? Color.mint : Color.mint.opacity(0.45)).frame(width: 8, height: max(4, 40 * CGFloat(value) / top))
            }
        }
        .frame(height: 40, alignment: .bottom)
        .accessibilityElement()
        .accessibilityLabel("Runs each day this week, oldest first: \(values.map(String.init).joined(separator: ", "))")
    }
}

/// Work that stays in Gluons Web opens in the browser, where the person signs in themself.
struct WebLink: View {
    @Environment(AppModel.self) private var model
    @Environment(\.openURL) private var openURL
    let title: String
    let path: String

    init(_ title: String, path: String) { self.title = title; self.path = path }

    var body: some View {
        Button { openURL(model.configuration.webPage(path)) } label: { Label(title, systemImage: "arrow.up.right.square") }
            .accessibilityHint("Opens Gluons in your browser")
    }
}
