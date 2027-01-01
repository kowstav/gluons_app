import GluonsKit
import SwiftUI

struct ConnectionsView: View {
    @Environment(AppModel.self) private var model
    @State private var loader = Loader<[Connection]>()
    @State private var change = Change()

    var body: some View {
        Page {
            PageIntro("Your provider accounts stay yours. Connecting a service never grants permission to act.")
            Outcome(change: change)
            if let connections = loader.value {
                if connections.isEmpty { Card { EmptyNote(title: "Nothing connected yet", text: "You sign in to each service in your browser, so your passwords never pass through this app.", symbol: "link") } }
                ForEach(connections) { row($0) }
                WebLink("Connect or change a service", path: "/connections").buttonStyle(.secondary)
            }
        }
        .pageTitle("Connections")
        .loads(loader) { try await $0.connections() }
    }

    private func row(_ connection: Connection) -> some View {
        Card {
            Flow(endsAtEdge: true) {
                VStack(alignment: .leading, spacing: 4) {
                    Text(Words.system(connection.provider)).fontWeight(.semibold)
                    if let account = connection.accountDisplay { Text(verbatim: account).font(.callout).foregroundStyle(Color.ink2) }
                }
                Flow {
                    if connection.isConnected { Badge("Connected", tone: .action, symbol: "checkmark") } else { Badge(Words.sentence(Words.human(connection.status)), tone: .attention, symbol: "exclamationmark") }
                    if let place = Words.place(connection.environment) { Badge(place) }
                }
            }
            if !connection.accountConfirmed, connection.isConnected { Label("Confirm which account this is in Gluons Web before it can be used.", systemImage: "questionmark.circle").font(.callout).foregroundStyle(Color.attention) }
            Flow(endsAtEdge: true) {
                Text(connection.lastCheckedAt.map { "Checked \(Words.when($0))" } ?? "Not checked yet").font(.caption).foregroundStyle(Color.ink2)
                if model.organization?.can(.manageConnections) == true {
                    Button("Check now") { Task { await change.run("\(Words.system(connection.provider)) answered.", model: model) {
                        try await model.business?.verify(connection)
                        model.changed()
                    } } }.buttonStyle(.borderless).disabled(change.isBusy).accessibilityLabel("Check \(Words.system(connection.provider)) now")
                }
            }
        }
    }
}
