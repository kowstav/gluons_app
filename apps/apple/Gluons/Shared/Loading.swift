import GluonsKit
import SwiftUI

/// What a screen last read from the server. A failed read keeps what was there and says how old it is.
@MainActor @Observable
final class Loader<Value> {
    private(set) var value: Value?
    private(set) var error: (any Error)?
    private(set) var readAt: Date?
    private var turn = 0

    /// Written out because Swift 6.3.2 crashes when it optimises the one it would write itself. Only release builds show it.
    nonisolated deinit {}

    func read(_ work: () async throws -> Value) async throws {
        turn += 1
        let mine = turn
        do {
            let next = try await work()
            guard mine == turn else { return }
            value = next
            error = nil
            readAt = .now
        } catch is CancellationError {
            return
        } catch {
            guard mine == turn, !Task.isCancelled else { return }
            self.error = error
            throw error
        }
    }

    func update(_ change: (inout Value) -> Void) { if value != nil { change(&value!) } }
}

private struct LoadModifier<Value>: ViewModifier {
    @Environment(AppModel.self) private var model
    @Environment(\.scenePhase) private var scenePhase
    @Environment(\.isCovered) private var isCovered
    let loader: Loader<Value>
    let key: String
    /// Only part of the screen comes from the server, so the rest never waits behind a spinner.
    var isPart = false
    let work: (BusinessAPI) async throws -> Value

    private struct Key: Hashable { let revision: Int; let business: String?; let isVisible: Bool; let key: String }

    func body(content: Content) -> some View {
        page(content).banner {
            if let error = loader.error, loader.value != nil, let readAt = loader.readAt { stale(error, since: readAt) }
        }
    }

    /// What is on screen may be out of date, and someone could be about to decide on it.
    private func stale(_ error: any Error, since readAt: Date) -> some View {
        Flow(endsAtEdge: true) {
            Label("\(error.localizedDescription) This is from \(readAt.formatted(date: .omitted, time: .shortened)).", systemImage: "wifi.exclamationmark")
                .font(.callout).fixedSize(horizontal: false, vertical: true)
            Button("Try again") { Task { await read() } }.buttonStyle(.borderless)
        }
        .bannerStyle().seen(as: "stale-banner")
    }

    private func page(_ content: Content) -> some View {
        content
            .overlay {
                if loader.value == nil, !isPart {
                    if let error = loader.error {
                        ContentUnavailableView {
                            Label("Can't show this", systemImage: "exclamationmark.icloud")
                        } description: {
                            Text(error.localizedDescription).foregroundStyle(Color.ink2)
                        } actions: {
                            Button("Try again") { Task { await read() } }.buttonStyle(.primary)
                        }
                    } else { ProgressView().controlSize(.large).accessibilityLabel("Loading").countedAsWaiting() }
                }
            }
            .refreshable { await read() }
            .task(id: Key(revision: model.revision, business: model.organization?.id, isVisible: scenePhase != .background && !isCovered, key: key)) {
                guard scenePhase != .background, !isCovered else { return }
                repeat {
                    await read()
                    try? await Task.sleep(for: .seconds(30))
                } while !Task.isCancelled
            }
    }

    private func read() async {
        guard let business = model.business else { return }
        do {
            try await loader.read {
                #if DEBUG
                if Seen.isOffline { throw APIError(code: "OFFLINE", message: "You're offline. Connect to the internet and try again.", status: 0) }
                #endif
                return try await work(business)
            }
            #if DEBUG
            if loader.error == nil, loader.value != nil { Seen.reads["\(Value.self)", default: 0] += 1 }
            #endif
        } catch { await model.noticed(error) }
    }
}

extension View {
    /// Pinned over a page that scrolls beneath it, so a phone's large title keeps working.
    func banner(@ViewBuilder _ message: () -> some View) -> some View { safeAreaInset(edge: .top, spacing: 0, content: message) }

    /// The colour stops at the message. By default it would fill the space above and hide the page's title.
    func bannerStyle() -> some View { padding(12).background(Color.attentionSoft, ignoresSafeAreaEdges: .horizontal).foregroundStyle(Color.attention) }

    /// Reads when shown, when something changes, every 30 seconds while visible, and when pulled.
    func loads<Value>(_ loader: Loader<Value>, key: String = "", _ work: @escaping (BusinessAPI) async throws -> Value) -> some View {
        modifier(LoadModifier(loader: loader, key: key, work: work))
    }

    /// The same, for a screen that shows most of itself without the server.
    func reads<Value>(_ loader: Loader<Value>, _ work: @escaping (BusinessAPI) async throws -> Value) -> some View {
        modifier(LoadModifier(loader: loader, key: "", isPart: true, work: work))
    }
}

/// One change at a time, with its result in words beside where it was made.
@MainActor @Observable
final class Change {
    private(set) var isBusy = false
    var error: String?
    var notice: String?

    @discardableResult
    func run(_ done: String? = nil, model: AppModel? = nil, _ work: () async throws -> Void) async -> Bool {
        await report(model: model) { try await work(); return done }
    }

    /// For a change whose result is only known once the server answers.
    @discardableResult
    func report(model: AppModel? = nil, _ work: () async throws -> String?) async -> Bool {
        guard !isBusy else { return false }
        isBusy = true
        error = nil
        notice = nil
        defer { isBusy = false }
        do {
            notice = try await work()
            announce(notice)
            return true
        } catch is CancellationError { return false }
        catch {
            self.error = error.localizedDescription
            announce(self.error)
            await model?.noticed(error)
            return false
        }
    }

    /// Someone using VoiceOver hears the result without searching for it.
    private func announce(_ text: String?) { if let text { AccessibilityNotification.Announcement(text).post() } }
}

struct Outcome: View {
    let change: Change

    var body: some View {
        if let error = change.error {
            Label(error, systemImage: "exclamationmark.circle").foregroundStyle(Color.danger).font(.callout).accessibilityIdentifier("problem")
        } else if let notice = change.notice {
            Label(notice, systemImage: "checkmark.circle").foregroundStyle(Color.action).font(.callout).accessibilityIdentifier("done")
        }
    }
}

/// The scrolling page every work screen uses, no wider than text stays easy to read.
struct Page<Content: View>: View {
    var width: CGFloat = 760
    @ViewBuilder let content: Content

    var body: some View {
        ScrollView {
            VStack(alignment: .leading, spacing: 14) { content }
                .frame(maxWidth: width, alignment: .leading)
                .padding(.horizontal, 16).padding(.vertical, 14)
                .frame(maxWidth: .infinity)
        }
        .background(Color.canvas)
    }
}

struct PageIntro: View {
    let text: String
    init(_ text: String) { self.text = text }
    var body: some View { Text(text).font(.callout).foregroundStyle(Color.ink2).fixedSize(horizontal: false, vertical: true) }
}

/// Shown once a read says there is nothing, never while one is still running.
struct EmptyNote: View {
    let title: String
    let text: String
    let symbol: String

    var body: some View { ContentUnavailableView(title, systemImage: symbol, description: Text(text).foregroundStyle(Color.ink2)).padding(.vertical, 24).frame(maxWidth: .infinity) }
}

#if DEBUG
/// What is really on screen, for tests. The router can be right while the screen shows something else.
@MainActor enum Seen {
    /// Everywhere each message was drawn, other tabs included. Whether it is still there, only a picture can tell.
    static var frames: [String: [CGRect]] = [:]
    static var routes: [Route] = []
    /// How often each kind of page finished reading. A page that never read anything can't say it is out of date.
    static var reads: [String: Int] = [:]
    /// Pages showing only a spinner. A picture of one proves nothing about the page.
    static var waiting: Set<UUID> = []
    /// Lets a test see a screen whose next read fails.
    static var isOffline = false
}

/// A page under another one can still be loading, and isn't on screen.
private struct Waiting: ViewModifier {
    @Environment(\.isCovered) private var isCovered
    @State private var id = UUID()

    func body(content: Content) -> some View {
        content.onChange(of: isCovered, initial: true) { if isCovered { Seen.waiting.remove(id) } else { Seen.waiting.insert(id) } }.onDisappear { Seen.waiting.remove(id) }
    }
}
#endif

extension View {
    @ViewBuilder func countedAsWaiting() -> some View {
        #if DEBUG
        modifier(Waiting())
        #else
        self
        #endif
    }

    @ViewBuilder func seen(at route: Route) -> some View {
        #if DEBUG
        onAppear { Seen.routes.append(route) }.onDisappear { if let at = Seen.routes.lastIndex(of: route) { Seen.routes.remove(at: at) } }
        #else
        self
        #endif
    }

    @ViewBuilder func seen(as name: String) -> some View {
        #if DEBUG
        onGeometryChange(for: CGRect.self) { $0.frame(in: .global) } action: { Seen.frames[name, default: []].append($0) }
        #else
        self
        #endif
    }
}
