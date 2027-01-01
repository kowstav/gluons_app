import SwiftUI

/// Colours from docs/design/tokens.json, with dark versions. Amber means a person is needed and nothing else.
extension Color {
    static let canvas = Color(light: 0xF5F6F3, dark: 0x0B100E)
    static let surface = Color(light: 0xFFFFFF, dark: 0x161E1A)
    static let line = Color(light: 0xE7EAE6, dark: 0x2A3530)
    static let ink = Color(light: 0x0E1512, dark: 0xF1F5F2)
    static let ink2 = Color(light: 0x4A554F, dark: 0xB4C0BA)
    static let brand = Color(light: 0x0F2A1F, dark: 0x12382A)
    static let action = Color(light: 0x1D7A50, dark: 0x7BD9A8)
    static let onAction = Color(light: 0xFFFFFF, dark: 0x0B1F16)
    static let actionSoft = Color(light: 0xE3F2EA, dark: 0x17342A)
    static let mint = Color(light: 0x9BE7BF, dark: 0x9BE7BF)
    static let attention = Color(light: 0x8B5E12, dark: 0xF0C26B)
    static let attentionSoft = Color(light: 0xFFF6E5, dark: 0x33270F)
    static let danger = Color(light: 0xB3261E, dark: 0xFF9A90)

    nonisolated init(light: UInt32, dark: UInt32) {
        #if canImport(UIKit)
        self.init(uiColor: .adaptive(light: light, dark: dark))
        #else
        self.init(nsColor: .adaptive(light: light, dark: dark))
        #endif
    }
}

/// A thin layer of the words' own colour behind them. In light mode it stays this faint because green words on a stronger one, over
/// a tinted card, fall under 4.5 to 1.
nonisolated struct Wash: ShapeStyle {
    let tone: Color
    var isPressed = false

    init(_ tone: Color, isPressed: Bool = false) { self.tone = tone; self.isPressed = isPressed }

    func resolve(in environment: EnvironmentValues) -> Color { tone.opacity((environment.colorScheme == .dark ? 0.12 : 0.06) + (isPressed ? 0.08 : 0)) }
}

extension View {
    /// A form on the same ground as every other page, in place of the system's own grey.
    func formPage() -> some View { formStyle(.grouped).scrollContentBackground(.hidden).background(Color.canvas) }

    /// Words someone may want to copy. Only with a pointer: on an iPhone each line becomes a target too small to hit.
    @ViewBuilder func copyableByPointer() -> some View {
        #if os(macOS)
        textSelection(.enabled)
        #else
        self
        #endif
    }
}

#if canImport(UIKit)
typealias PlatformColor = UIColor
#else
typealias PlatformColor = NSColor
#endif

extension PlatformColor {
    nonisolated private convenience init(hex: UInt32) {
        self.init(red: CGFloat(hex >> 16 & 0xFF) / 255, green: CGFloat(hex >> 8 & 0xFF) / 255, blue: CGFloat(hex & 0xFF) / 255, alpha: 1)
    }

    /// Off the main actor on purpose. While something animates, SwiftUI on an iPhone asks for the colour on its own drawing thread,
    /// and a closure tied to the main actor closes the app there.
    nonisolated static func adaptive(light: UInt32, dark: UInt32) -> PlatformColor {
        #if canImport(UIKit)
        UIColor { UIColor(hex: $0.userInterfaceStyle == .dark ? dark : light) }
        #else
        NSColor(name: nil) { NSColor(hex: $0.bestMatch(from: [.aqua, .darkAqua]) == .darkAqua ? dark : light) }
        #endif
    }
}

/// The filled button for the one main step on a screen.
struct PrimaryButton: ButtonStyle {
    var wide = false
    @Environment(\.isEnabled) private var isEnabled

    func makeBody(configuration: Configuration) -> some View {
        ButtonLabel(configuration: configuration, wide: wide)
            .foregroundStyle(Color.onAction)
            .background(Color.action.opacity(isEnabled ? (configuration.isPressed ? 0.8 : 1) : 0.45), in: .rect(cornerRadius: 12))
    }
}

struct SecondaryButton: ButtonStyle {
    var wide = false
    var tone = Color.action
    @Environment(\.isEnabled) private var isEnabled

    func makeBody(configuration: Configuration) -> some View {
        ButtonLabel(configuration: configuration, wide: wide)
            .foregroundStyle(tone.opacity(isEnabled ? 1 : 0.45))
            .background(Wash(tone, isPressed: configuration.isPressed), in: .rect(cornerRadius: 12))
            .overlay { RoundedRectangle(cornerRadius: 12).strokeBorder(tone.opacity(isEnabled ? 0.24 : 0.12)) }
    }
}

private struct ButtonLabel: View {
    let configuration: ButtonStyleConfiguration
    let wide: Bool
    #if os(macOS)
    private let height: CGFloat = 32
    #else
    // Apple's smallest comfortable touch target.
    private let height: CGFloat = 44
    #endif

    var body: some View {
        configuration.label
            .font(.body.weight(.semibold))
            .multilineTextAlignment(.center)
            .padding(.horizontal, 16).padding(.vertical, 6)
            .frame(maxWidth: wide ? .infinity : nil, minHeight: height)
            .contentShape(.rect(cornerRadius: 12))
    }
}

extension ButtonStyle where Self == PrimaryButton {
    static var primary: PrimaryButton { PrimaryButton() }
    static var primaryWide: PrimaryButton { PrimaryButton(wide: true) }
}

extension ButtonStyle where Self == SecondaryButton {
    static var secondary: SecondaryButton { SecondaryButton() }
    static var secondaryWide: SecondaryButton { SecondaryButton(wide: true) }
    static var destructive: SecondaryButton { SecondaryButton(tone: .danger) }
}

struct Card<Content: View>: View {
    var tone = Color.surface
    @ViewBuilder let content: Content

    var body: some View {
        VStack(alignment: .leading, spacing: 12) { content }
            .frame(maxWidth: .infinity, alignment: .leading)
            .padding(16)
            .background(tone, in: .rect(cornerRadius: 18))
            .overlay { RoundedRectangle(cornerRadius: 18).strokeBorder(Color.line) }
    }
}

/// Things side by side that move to the next line when they don't fit, so large text never breaks a word or an amount.
nonisolated struct Flow: Layout {
    var spacing: CGFloat = 8
    /// Puts the last thing at the far edge of its line.
    var endsAtEdge = false

    struct Line { var items: [(index: Int, size: CGSize)] = []; var width: CGFloat = 0; var height: CGFloat = 0 }

    private func lines(_ subviews: Subviews, within width: CGFloat) -> [Line] {
        lines(subviews.map { subview in
            let size = subview.sizeThatFits(.unspecified)
            return size.width > width ? subview.sizeThatFits(ProposedViewSize(width: width, height: nil)) : size
        }, within: width)
    }

    /// Asked twice: for the size, and then inside exactly that size to place things. Both have to break in the same places, or the
    /// second answer needs a line nobody left room for and lands on what is below.
    func lines(_ sizes: [CGSize], within width: CGFloat) -> [Line] {
        var lines = [Line()]
        for (index, size) in sizes.enumerated() {
            if !lines[lines.count - 1].items.isEmpty, lines[lines.count - 1].width + (spacing + size.width) > width + 0.01 { lines.append(Line()) }
            let last = lines.count - 1
            lines[last].width += (lines[last].items.isEmpty ? 0 : spacing) + size.width
            lines[last].height = max(lines[last].height, size.height)
            lines[last].items.append((index, size))
        }
        return lines
    }

    func sizeThatFits(proposal: ProposedViewSize, subviews: Subviews, cache: inout ()) -> CGSize {
        let width = proposal.width ?? .infinity
        let lines = lines(subviews, within: width)
        let widest = lines.map(\.width).max() ?? 0
        return CGSize(width: endsAtEdge && width.isFinite ? width : min(widest, width), height: lines.map(\.height).reduce(0, +) + spacing * CGFloat(lines.count - 1))
    }

    func placeSubviews(in bounds: CGRect, proposal: ProposedViewSize, subviews: Subviews, cache: inout ()) {
        var y = bounds.minY
        for line in lines(subviews, within: bounds.width) {
            var x = bounds.minX
            for (index, size) in line.items {
                if endsAtEdge, index == subviews.count - 1, line.items.count > 1 { x = bounds.maxX - size.width }
                subviews[index].place(at: CGPoint(x: x, y: y + (line.height - size.height) / 2), proposal: ProposedViewSize(size))
                x += size.width + spacing
            }
            y += line.height + spacing
        }
    }
}

/// Segments, or a menu when text is too large for the choices to fit side by side.
private struct ChoiceStyle: ViewModifier {
    @Environment(\.dynamicTypeSize) private var size
    func body(content: Content) -> some View { if size.isAccessibilitySize { content.pickerStyle(.menu) } else { content.pickerStyle(.segmented) } }
}

extension View { func choiceStyle() -> some View { modifier(ChoiceStyle()).labelsHidden() } }

struct Badge: View {
    let text: String
    var tone = Color.ink2
    var symbol: String?

    init(_ text: String, tone: Color = .ink2, symbol: String? = nil) {
        self.text = text
        self.tone = tone
        self.symbol = symbol
    }

    var body: some View {
        HStack(spacing: 4) {
            if let symbol { Image(systemName: symbol).imageScale(.small).accessibilityHidden(true) }
            Text(text)
        }
        .font(.caption.weight(.semibold))
        .foregroundStyle(tone)
        .padding(.horizontal, 8).padding(.vertical, 3)
        .background(Wash(tone), in: .capsule)
    }
}

/// The picture at the start of a row or a post.
struct Tile: View {
    let symbol: String
    var tone = Color.action
    @ScaledMetric(relativeTo: .body) private var size: CGFloat = 40

    var body: some View {
        Image(systemName: symbol).font(.body.weight(.medium)).foregroundStyle(tone).frame(width: min(size, 64), height: min(size, 64))
            .background(tone.opacity(0.1), in: .rect(cornerRadius: 12)).accessibilityHidden(true)
    }
}

/// The mark from the installed web icon.
struct BrandMark: View {
    var size: CGFloat = 56

    var body: some View {
        Image("Mark").resizable().scaledToFit().frame(width: size, height: size).clipShape(.rect(cornerRadius: size * 0.25)).accessibilityHidden(true)
    }
}
