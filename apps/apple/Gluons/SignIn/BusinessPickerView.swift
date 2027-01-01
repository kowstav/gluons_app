import GluonsKit
import SwiftUI

struct BusinessPickerView: View {
    @Environment(AppModel.self) private var model
    @State private var change = Change()
    @State private var isCreating = false

    var body: some View {
        let businesses = model.session?.organizations ?? []
        SignInPage {
            if businesses.isEmpty || isCreating {
                NewBusinessForm(change: change, canCancel: !businesses.isEmpty) { isCreating = false }
            } else {
                Text("Choose your business.").font(.title.weight(.bold)).accessibilityAddTraits(.isHeader)
                Text("Each business has its own connections, people, permissions and budget.").foregroundStyle(Color.ink2)
                ForEach(businesses) { business in
                    Button { Task { await change.run { try await model.open(business: business.id) } } } label: {
                        HStack {
                            VStack(alignment: .leading, spacing: 2) {
                                Text(business.name).fontWeight(.semibold)
                                Text(Words.sentence(Words.human(business.role))).font(.caption).foregroundStyle(Color.ink2)
                            }
                            Spacer()
                            Image(systemName: "chevron.forward").foregroundStyle(Color.ink2).accessibilityHidden(true)
                        }
                        .padding(.vertical, 8).frame(maxWidth: .infinity, alignment: .leading)
                    }
                    .buttonStyle(.secondaryWide).disabled(change.isBusy).accessibilityIdentifier("business-\(business.name)")
                }
                Outcome(change: change)
                Button("Add another business") { change.error = nil; isCreating = true }.buttonStyle(.borderless)
            }
            Divider()
            HStack {
                Text(model.session?.user.email ?? "").font(.footnote).foregroundStyle(Color.ink2).lineLimit(1).truncationMode(.middle)
                Spacer()
                Button("Sign out") { Task { await model.signOut() } }.buttonStyle(.borderless)
            }
            // Someone with no business can still close their account, as the App Store requires.
            if businesses.isEmpty { CloseAccountButton() }
        }
    }
}

private struct NewBusinessForm: View {
    @Environment(AppModel.self) private var model
    let change: Change
    let canCancel: Bool
    let cancel: () -> Void
    @State private var name = ""
    @State private var industry = ""
    @State private var country = Locale.current.region?.identifier ?? ""

    private static let countries = Locale.Region.isoRegions.filter { $0.identifier.count == 2 && $0.identifier.allSatisfy(\.isLetter) }
        .map { (id: $0.identifier, name: Locale.current.localizedString(forRegionCode: $0.identifier) ?? $0.identifier) }.sorted { $0.name.localizedCompare($1.name) == .orderedAscending }

    var body: some View {
        Text("Set up your business.").font(.title.weight(.bold)).accessibilityAddTraits(.isHeader)
        Text("You'll be its owner. Nothing runs until you connect an account and set what Gluons may do.").foregroundStyle(Color.ink2)
        TextField("Business name", text: $name).accessibilityLabel("Business name").textContentType(.organizationName).accessibilityIdentifier("business-name")
        TextField("What it does (optional)", text: $industry).accessibilityLabel("What it does, optional")
        Picker("Country", selection: $country) {
            Text("Not chosen").tag("")
            ForEach(Self.countries, id: \.id) { Text($0.name).tag($0.id) }
        }
        Button("Create business") {
            let kind = industry.trimmingCharacters(in: .whitespaces)
            Task { await change.run {
                try await model.account.createBusiness(name: name.trimmingCharacters(in: .whitespaces), industry: kind.isEmpty ? nil : kind, country: country.isEmpty ? nil : country)
                await model.refresh()
            } }
        }
        .buttonStyle(.primaryWide).disabled(change.isBusy || name.trimmingCharacters(in: .whitespaces).isEmpty)
        Outcome(change: change)
        if canCancel { Button("Not now", action: cancel).buttonStyle(.borderless) }
    }
}
