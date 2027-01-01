import GluonsKit
import SwiftUI
import UniformTypeIdentifiers

/// Taking data away, and closing a business or the account. All of it works without leaving the app.
struct DataView: View {
    @Environment(AppModel.self) private var model
    @State private var change = Change()
    @State private var file: ExportFile?
    @State private var progress: (done: Int, of: Int)?
    @State private var export: Task<Void, Never>?
    @State private var isClosing = false

    var body: some View {
        Form {
            Section {
                if let organization = model.organization, organization.can(.exportData) {
                    Button { start { business in
                        let data = try await business.exportEverything(name: organization.name) { done, all in await MainActor.run { progress = (done, all) } }
                        return ExportFile(data: data, name: "\(organization.name) export")
                    } } label: { Label("Download the records of \(organization.name)", systemImage: "square.and.arrow.down").multilineTextAlignment(.leading) }
                }
                Button { start { _ in ExportFile(data: try await model.account.export(), name: "Gluons account export") } } label: { Label("Download your account data", systemImage: "person.text.rectangle").multilineTextAlignment(.leading) }.accessibilityIdentifier("export-account")
                if let progress { HStack { ProgressView(value: Double(progress.done), total: Double(max(progress.of, 1))); Button("Stop") { export?.cancel() } } }
                Outcome(change: change)
            } header: { Text("Take your data").foregroundStyle(Color.ink2) } footer: { Text("Readable files with every record Gluons keeps for you. They can hold customer details, so store them safely.").foregroundStyle(Color.ink2) }
            .disabled(change.isBusy && progress == nil)
            if let organization = model.organization, organization.role == "owner" {
                Section { Button("Close \(organization.name)…", role: .destructive) { isClosing = true }.foregroundStyle(Color.danger) } header: { Text("Close this business").foregroundStyle(Color.ink2) } footer: { Text("Gluons stops all work, disconnects every service and deletes the records after a waiting period.").foregroundStyle(Color.ink2) }
            }
            Section { CloseAccountButton() } header: { Text("Close your account").foregroundStyle(Color.ink2) } footer: { Text("Your sign-in, passkey and personal details are erased. A business you alone own has to be closed or handed over first.").foregroundStyle(Color.ink2) }
        }
        .formPage().buttonStyle(.borderless).pageTitle("Your data and closing")
        .fileExporter(isPresented: Binding(get: { file != nil }, set: { if !$0 { file = nil } }), document: file, contentType: .json, defaultFilename: file?.name) { result in
            if case .failure(let error) = result { change.error = error.localizedDescription } else if case .success = result { change.notice = "Saved." }
        }
        .sheet(isPresented: $isClosing) { if let organization = model.organization { CloseBusinessView(organization: organization) } }
        .onDisappear { export?.cancel() }
    }

    private func start(_ work: @escaping (BusinessAPI) async throws -> ExportFile) {
        export = Task {
            await change.run(model: model) { if let business = model.business { file = try await work(business) } }
            progress = nil
        }
    }
}

struct ExportFile: FileDocument {
    static let readableContentTypes = [UTType.json]
    let data: Data
    let name: String

    init(data: Data, name: String) { self.data = data; self.name = name }
    init(configuration: ReadConfiguration) throws { data = configuration.file.regularFileContents ?? Data(); name = "" }
    func fileWrapper(configuration: WriteConfiguration) -> FileWrapper { FileWrapper(regularFileWithContents: data) }
}

private struct CloseBusinessView: View {
    @Environment(AppModel.self) private var model
    @Environment(\.dismiss) private var dismiss
    let organization: Organization
    @State private var name = ""
    @State private var hasExport = false
    @State private var report: ClosingReport?
    @State private var change = Change()

    var body: some View {
        NavigationStack {
            Form {
                if let report {
                    Section { Label("\(organization.name) is closed.", systemImage: "checkmark.circle") }
                    if !report.needsManualAction.isEmpty { Section { ForEach(Array(report.needsManualAction.enumerated()), id: \.offset) { _, item in LabeledContent(Words.system(item.provider)) { Text(item.action).foregroundStyle(Color.ink2) } } } header: { Text("You still need to").foregroundStyle(Color.ink2) } }
                    if !report.notDone.isEmpty { Section { ForEach(report.notDone, id: \.self) { Text($0) } } header: { Text("What closing doesn't do").foregroundStyle(Color.ink2) } }
                    if !report.retained.isEmpty { Section { ForEach(Array(report.retained.enumerated()), id: \.offset) { _, item in LabeledContent(Words.label(item.table)) { Text(item.reason).foregroundStyle(Color.ink2) } } } header: { Text("What is kept, and why").foregroundStyle(Color.ink2) } }
                } else {
                    Section { Text("All work stops now and every service is disconnected. Orders, payments and messages that already happened at a provider stay there.") }
                    Section {
                        Toggle("I have the records I need", isOn: $hasExport)
                        TextField("Type \(organization.name) to confirm", text: $name).autocorrectionDisabled()
                        Outcome(change: change)
                    }
                }
            }
            .formPage().navigationTitle("Close \(organization.name)?")
            .toolbar {
                if report == nil {
                    ToolbarItem(placement: .cancellationAction) { Button("Not now") { dismiss() } }
                    ToolbarItem(placement: .destructiveAction) { Button("Close business", role: .destructive) { Task { await change.run {
                        report = try await model.business?.closeBusiness(confirming: name, exportAcknowledged: hasExport)
                    } } }.disabled(change.isBusy || !hasExport || name != organization.name) }
                } else { ToolbarItem(placement: .confirmationAction) { Button("Done") { dismiss(); Task { await model.refresh() } } } }
            }
        }
        .interactiveDismissDisabled(report != nil || change.isBusy)
        #if os(macOS)
        .frame(minWidth: 480, minHeight: 380)
        #endif
    }
}

/// Reachable with and without a business, because an account can always be closed from inside the app.
struct CloseAccountButton: View {
    @Environment(AppModel.self) private var model
    @State private var isAsking = false

    var body: some View {
        Button("Close my account…", role: .destructive) { isAsking = true }.buttonStyle(.borderless).foregroundStyle(Color.danger).accessibilityIdentifier("close-account").sheet(isPresented: $isAsking) { CloseAccountView() }
    }
}

private struct CloseAccountView: View {
    @Environment(AppModel.self) private var model
    @Environment(\.dismiss) private var dismiss
    @State private var status: AccountStatus?
    @State private var email = ""
    @State private var change = Change()

    var body: some View {
        let own = model.session?.user.email ?? ""
        NavigationStack {
            Form {
                if let status, !status.onlyOwnerOf.isEmpty {
                    Section { Text("You are the only owner of \(status.onlyOwnerOf.map(\.name).formatted()). Close it first, or make someone else an owner in Gluons Web.") }
                } else if status != nil {
                    Section { Text("This can't be undone. You leave every business you belong to, and your sign-in stops working everywhere.") }
                    Section { TextField("Type \(own) to confirm", text: $email).autocorrectionDisabled()
                        #if os(iOS)
                        .keyboardType(.emailAddress).textInputAutocapitalization(.never)
                        #endif
                        .accessibilityIdentifier("confirm-email")
                    }
                } else { ProgressView() }
                Outcome(change: change)
            }
            .formPage().navigationTitle("Close your account?")
            .toolbar {
                ToolbarItem(placement: .cancellationAction) { Button("Not now") { dismiss() } }
                ToolbarItem(placement: .destructiveAction) { Button("Close account", role: .destructive) { Task { await change.run(model: model) {
                    try await model.account.close(confirming: email.trimmingCharacters(in: .whitespaces))
                    await model.beforeSignOut?()
                    dismiss()
                    await model.forget(notice: "Your account is closed.")
                } } }.disabled(change.isBusy || status?.onlyOwnerOf.isEmpty != true || email.trimmingCharacters(in: .whitespaces).lowercased() != own.lowercased()) }
            }
        }
        .task { await change.run { status = try await model.account.status() } }
        #if os(macOS)
        .frame(minWidth: 440, minHeight: 300)
        #endif
    }
}
