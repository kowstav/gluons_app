import SwiftUI

/// A row that opens and closes what is under it, from anywhere on the row. The system's own on a Mac opens only from its small
/// triangle, and VoiceOver is offered no way to press that.
struct FoldButton<Name: View>: View {
    @Environment(\.accessibilityReduceMotion) private var reduceMotion
    @Binding var isOpen: Bool
    @ViewBuilder let name: Name

    var body: some View {
        Button { withAnimation(reduceMotion ? nil : .smooth(duration: 0.25)) { isOpen.toggle() } } label: {
            HStack(spacing: 8) {
                name
                Spacer(minLength: 0)
                Image(systemName: "chevron.right").font(.footnote.weight(.semibold)).foregroundStyle(Color.ink2).rotationEffect(.degrees(isOpen ? 90 : 0)).accessibilityHidden(true)
            }
            .frame(minHeight: 28).contentShape(.rect.inset(by: -6))
        }
        .buttonStyle(.plain).accessibilityValue(isOpen ? "Open" : "Closed")
    }
}

/// Used in place of DisclosureGroup, which VoiceOver sees as that triangle whatever style it is given.
struct Fold<Content: View>: View {
    let title: String
    @State private var isOpen = false
    @ViewBuilder let content: Content

    init(_ title: String, @ViewBuilder content: () -> Content) { self.title = title; self.content = content() }

    var body: some View {
        VStack(alignment: .leading, spacing: 0) {
            FoldButton(isOpen: $isOpen) { Text(title) }
            if isOpen { content }
        }
    }
}
