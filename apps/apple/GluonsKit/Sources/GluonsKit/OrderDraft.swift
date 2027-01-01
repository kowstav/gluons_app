import Foundation

/// Someone's corrections to an order Gluons would not guess at. Nothing is decided here; the server checks it all again.
public struct OrderDraft: Equatable, Sendable {
    public struct Line: Identifiable, Equatable, Sendable {
        public let id: Int
        public let raw: String
        public let problems: [String]
        let candidates: [String]
        public var sku: String
        public var quantity: String

        public var count: Int? { Int(quantity.trimmingCharacters(in: .whitespaces)).flatMap { (1...1_000_000).contains($0) ? $0 : nil } }
    }

    public let order: OrderReview
    public var lines: [Line]
    public var deliveryDate: String?
    private let original: [Line]

    public init(_ order: OrderReview) {
        self.order = order
        lines = order.lines.enumerated().map { at, line in
            let whole = line.quantity.flatMap { Int(exactly: $0) }.flatMap { $0 > 0 ? String($0) : nil }
            return Line(id: at, raw: line.raw ?? "", problems: line.problems ?? [], candidates: line.candidates ?? [], sku: line.sku ?? "", quantity: whole ?? "")
        }
        original = lines
        deliveryDate = order.deliveryDate
    }

    /// Every line was understood and nobody changed one, so the person only confirms.
    public var wasReadCleanly: Bool { !original.isEmpty && lines == original && original.allSatisfy { !$0.sku.isEmpty && $0.problems.isEmpty } }
    public var isComplete: Bool { !lines.isEmpty && lines.allSatisfy { $0.count != nil && !$0.sku.isEmpty } }

    /// Products that could fit come first. The rest stay in name order.
    public func choices(for line: Line) -> [OrderReview.Item] {
        order.items.filter { line.candidates.contains($0.sku) } + order.items.filter { !line.candidates.contains($0.sku) }
    }

    public mutating func addLine() { lines.append(Line(id: (lines.map(\.id).max() ?? -1) + 1 + original.count, raw: "", problems: [], candidates: [], sku: "", quantity: "")) }

    public var resolution: JSONValue {
        var fields: [String: JSONValue] = [:]
        if let deliveryDate, deliveryDate != order.deliveryDate { fields["delivery_date"] = .string(deliveryDate) }
        if !wasReadCleanly {
            fields["lines"] = .array(lines.map { line in
                var row: [String: JSONValue] = ["raw": .string(line.raw.isEmpty ? line.sku : line.raw), "item_text": .string(line.sku), "quantity": .integer(Int64(line.count ?? 0))]
                if let unit = order.items.first(where: { $0.sku == line.sku })?.unit { row["unit"] = .string(unit) }
                return .object(row)
            })
        }
        return .object(fields)
    }
}
