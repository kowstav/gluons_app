import Foundation

/// The feed by day in the business's own time zone, with repeats of one alert folded together, like Gluons Web.
public struct FeedDay: Identifiable, Equatable, Sendable {
    public struct Post: Identifiable, Equatable, Sendable {
        public let id: String
        /// Newest first.
        public let entries: [Notice]
        public var newest: Notice { entries[0] }
        public var needsYou: Bool { entries.contains(where: \.needsYou) }
        public var unread: Int { entries.count { !$0.read } }
    }

    public let id: String
    public let date: Date
    public let posts: [Post]

    public static func group(_ entries: [Notice], timeZone: TimeZone) -> [FeedDay] {
        var calendar = Calendar(identifier: .gregorian)
        calendar.timeZone = timeZone
        struct Key: Hashable { let day: Date; let kind, title, severity: String }
        var days: [Date] = [], keys: [Date: [Key]] = [:], posts: [Key: [Notice]] = [:]
        for entry in entries.sorted(by: { ($0.createdAt, $0.id) > ($1.createdAt, $1.id) }) {
            let day = calendar.startOfDay(for: entry.createdAt)
            let key = Key(day: day, kind: entry.kind, title: entry.title, severity: entry.severity)
            if keys[day] == nil { days.append(day) }
            if posts[key] == nil { keys[day, default: []].append(key) }
            posts[key, default: []].append(entry)
        }
        return days.map { day in
            FeedDay(id: "\(day.timeIntervalSince1970)", date: day, posts: keys[day, default: []].map { key in
                let entries = posts[key, default: []]
                // The oldest entry keeps its id when a newer repeat arrives, so an open post stays open.
                return Post(id: entries.last?.id ?? "", entries: entries)
            })
        }
    }
}
