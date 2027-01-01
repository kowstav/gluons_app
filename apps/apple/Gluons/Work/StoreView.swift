import GluonsKit
import SwiftUI

/// Pictures of products that come with the app. A name from the server can only pick one of these, never a file or an address.
struct Shirts: View {
    private static let known: [String: (picture: String, ground: Color)] = [
        "night_owl": ("NightOwl", Color(light: 0xDDD8CB, dark: 0xDDD8CB)), "slow_tide": ("SlowTide", Color(light: 0xC9D8DA, dark: 0xC9D8DA)),
        "day_one": ("DayOne", Color(light: 0xE5DFC9, dark: 0xE5DFC9))]
    let designs: [String]
    var height: CGFloat = 200
    var corner: CGFloat = 16

    static func has(_ design: String) -> Bool { known[design] != nil }

    var body: some View {
        let shown = designs.filter(Self.has).prefix(3)
        if !shown.isEmpty {
            HStack(spacing: 4) {
                ForEach(Array(shown), id: \.self) { design in
                    if let item = Self.known[design] {
                        item.ground.overlay { Image(item.picture).resizable().scaledToFit().padding(height * 0.07).shadow(color: .black.opacity(0.18), radius: 8, y: 8) }
                    }
                }
            }
            .frame(height: height).clipShape(.rect(cornerRadius: corner)).accessibilityHidden(true)
        }
    }
}

/// The shop as a small card on Live.
struct StoreCard: View {
    let shop: StorePreview

    var body: some View {
        VStack(spacing: 0) {
            Shirts(designs: shop.products.map(\.id), height: 132, corner: 0)
            HStack {
                VStack(alignment: .leading, spacing: 2) {
                    Text(shop.name).fontWeight(.semibold)
                    Text("Store preview, not published").font(.callout).foregroundStyle(Color.ink2)
                }
                Spacer()
                Image(systemName: "chevron.forward").foregroundStyle(Color.ink2).accessibilityHidden(true)
            }
            .padding(16)
        }
        .background(Color.surface).clipShape(.rect(cornerRadius: 18)).overlay { RoundedRectangle(cornerRadius: 18).strokeBorder(Color.line) }
    }
}

/// What a shopper would see, and where each price came from.
struct StoreView: View {
    let plan: String
    @State private var loader = Loader<StorePreview>()

    var body: some View {
        Page(width: 640) {
            if let shop = loader.value { content(shop) }
        }
        .pageTitle(loader.value?.name ?? "Your store")
        #if os(iOS)
        .navigationBarTitleDisplayMode(.inline)
        #endif
        .loads(loader, key: plan) { try await $0.store(for: plan) }
    }

    @ViewBuilder private func content(_ shop: StorePreview) -> some View {
        Badge("Preview. Nothing is published.", symbol: "eye")
        if let lead = shop.products.first {
            VStack(alignment: .leading, spacing: 10) {
                Shirts(designs: [lead.id], height: 300, corner: 22)
                HStack(alignment: .firstTextBaseline) {
                    VStack(alignment: .leading, spacing: 2) { Text(lead.name).font(.title2.weight(.bold)); Text(lead.colour).foregroundStyle(Color.ink2) }
                    Spacer()
                    Text(Words.money(lead.price, currency: shop.currency)).font(.title2.weight(.bold)).monospacedDigit()
                }
                .accessibilityElement(children: .combine)
            }
        }
        HStack(alignment: .top, spacing: 12) {
            ForEach(shop.products.dropFirst()) { product in
                VStack(alignment: .leading, spacing: 6) {
                    Shirts(designs: [product.id], height: 190)
                    Text(product.name).fontWeight(.semibold)
                    Text(product.colour).font(.callout).foregroundStyle(Color.ink2)
                    Text(Words.money(product.price, currency: shop.currency)).fontWeight(.semibold).monospacedDigit()
                }
                .frame(maxWidth: .infinity, alignment: .leading).accessibilityElement(children: .combine)
            }
        }
        Card {
            Text("Behind the prices").font(.headline).accessibilityAddTraits(.isHeader)
            Text("Each shirt costs about \(Words.money(shop.estimatedCosts.shirt, currency: shop.currency)) to print and \(Words.money(shop.estimatedCosts.shipping, currency: shop.currency)) to ship. Gluons priced them to keep at least \(percent(shop.marginFloorPct)) of every sale.")
                .font(.callout).foregroundStyle(Color.ink2).fixedSize(horizontal: false, vertical: true)
            ForEach(shop.products) { product in
                Divider()
                Flow(endsAtEdge: true) {
                    Text(product.name)
                    if product.isYourPrice { Badge("Your price", tone: .action) }
                    Text("You keep \(percent(product.marginPct))").fontWeight(.semibold).monospacedDigit()
                }
            }
            Text(shop.note).font(.footnote).foregroundStyle(Color.ink2).fixedSize(horizontal: false, vertical: true)
            WebLink("Connect a real store", path: "/providers").buttonStyle(.primaryWide)
        }
    }

    private func percent(_ text: String) -> String { Decimal(string: text, locale: Locale(identifier: "en_US_POSIX")).map { "\(NSDecimalNumber(decimal: $0).intValue)%" } ?? text }
}
