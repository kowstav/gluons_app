import Foundation

/// A stored record as labelled facts a person can check. Empty fields are left out; nothing else is.
public struct Fact: Identifiable, Equatable, Sendable {
    public indirect enum Value: Equatable, Sendable {
        case text(String)
        case table(columns: [String], rows: [[String]])
        case group([Fact])
        case groups([[Fact]])
    }

    public let id: String
    public let label: String
    public let value: Value
}

public struct FactChange: Identifiable, Equatable, Sendable {
    public let id: String
    public let label: String
    public let before: Fact.Value?
    public let after: Fact.Value?
}

public enum Facts {
    /// What someone checks first. The server stores records without an order, so the rest follow by name.
    private static let first = ["customer", "customer_name", "to", "recipient", "recipients", "subject", "title", "name", "items", "lines", "sku", "item",
                                "item_code", "item_name", "description", "quantity", "qty", "unit", "unit_price_minor", "amount_minor", "total_minor", "grand_total", "delivery_date"]

    public static func read(_ value: JSONValue?, currency: String? = nil, hiding: Set<String> = []) -> [Fact] {
        guard let fields = value?.object else { return [] }
        let unit = currency ?? fields["currency"]?.string ?? "USD"
        return ordered(fields.keys).compactMap { key in
            guard let item = fields[key], !item.isEmpty, !hiding.contains(key), key != "currency" else { return nil }
            return Fact(id: key, label: Words.label(key), value: display(item, key: key, currency: unit))
        }
    }

    /// Only the fields that would be different afterwards.
    public static func changes(from before: JSONValue?, to after: JSONValue?, currency: String? = nil) -> [FactChange] {
        let old = before?.object ?? [:], new = after?.object ?? [:]
        let unit = currency ?? new["currency"]?.string ?? old["currency"]?.string ?? "USD"
        return ordered(Set(old.keys).union(new.keys)).filter { old[$0] != new[$0] }.map { key in
            let shown = { (item: JSONValue?) in item.flatMap { $0.isEmpty ? nil : display($0, key: key, currency: unit) } }
            return FactChange(id: key, label: Words.label(key), before: shown(old[key]), after: shown(new[key]))
        }
    }

    private static func ordered(_ keys: some Sequence<String>) -> [String] {
        let rank = { (key: String) in first.firstIndex(of: key) ?? first.count }
        return keys.sorted { (rank($0), $0) < (rank($1), $1) }
    }

    private static func display(_ value: JSONValue, key: String, currency: String) -> Fact.Value {
        switch value {
        case .object: return .group(read(value, currency: value["currency"]?.string ?? currency))
        case .array(let list):
            if list.allSatisfy(\.isSimple) { return .text(list.map { text($0, key: key, currency: currency) }.joined(separator: ", ")) }
            let rows = list.compactMap(\.object)
            // A mixed list has no table or group form that shows everything.
            guard rows.count == list.count else { return .text(value.prettyPrinted) }
            let columns = ordered(Set(rows.flatMap { row in row.filter { !$0.value.isEmpty && $0.key != "currency" }.keys }))
            let isFlat = rows.allSatisfy { $0.values.allSatisfy { $0.isSimple || $0.isEmpty } }
            guard isFlat, columns.count <= 4 else { return .groups(list.map { read($0, currency: $0["currency"]?.string ?? currency) }) }
            return .table(columns: columns.map(Words.label), rows: rows.map { row in
                let unit = row["currency"]?.string ?? currency
                return columns.map { column in row[column].map { $0.isEmpty ? "" : text($0, key: column, currency: unit) } ?? "" }
            })
        default: return .text(text(value, key: key, currency: currency))
        }
    }

    static func text(_ value: JSONValue, key: String, currency: String) -> String {
        let isMinor = key.hasSuffix("_minor") || key.contains("_minor_") || key == "minor"
        switch value {
        case .null: return ""
        case .bool(let flag): return flag ? "Yes" : "No"
        case .integer(let number):
            if isMinor { return Words.amount(minor: number, currency: currency) }
            return key.hasSuffix("_usd") ? Words.dollars(Decimal(number)) : number.formatted()
        case .number(let number):
            if key.hasSuffix("_usd") { return Words.dollars(Decimal(number)) }
            return number.formatted(.number.precision(.significantDigits(1...15)))
        case .string(let text):
            if key.hasSuffix("_usd"), let amount = Words.dollars(text) { return amount }
            if let day = day(text) { return day.formatted(date: .abbreviated, time: .omitted) }
            if text.count >= 19, text.contains("T"), text.first?.isNumber == true, let moment = Timestamp.parse(text) { return Words.when(moment) }
            return key.hasSuffix("action") || key.hasSuffix("actions") || key.hasSuffix("_for") ? Words.action(text) : text
        case .array, .object: return value.prettyPrinted
        }
    }

    /// A day has no time zone, so it is read as noon on this device and never slips to the day before.
    public static func day(_ text: String) -> Date? {
        let parts = text.split(separator: "-", omittingEmptySubsequences: false)
        guard text.utf8.count == 10, parts.map(\.count) == [4, 2, 2], let year = Int(parts[0]), let month = Int(parts[1]), let day = Int(parts[2]) else { return nil }
        let calendar = Calendar(identifier: .gregorian)
        guard let date = calendar.date(from: DateComponents(year: year, month: month, day: day, hour: 12)) else { return nil }
        return calendar.dateComponents([.year, .month, .day], from: date) == DateComponents(year: year, month: month, day: day) ? date : nil
    }

    public static func dayText(_ date: Date) -> String {
        let parts = Calendar(identifier: .gregorian).dateComponents([.year, .month, .day], from: date)
        return String(format: "%04d-%02d-%02d", parts.year ?? 0, parts.month ?? 0, parts.day ?? 0)
    }
}
