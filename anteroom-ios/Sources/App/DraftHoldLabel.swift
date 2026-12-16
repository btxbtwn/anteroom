import SwiftUI

/// A draft the seller parked ("Needs model photo"): it can't be marked ready
/// or scheduled until the hold is cleared (the web's DraftHoldTag).
struct DraftHoldLabel: View {
    let reason: String

    var body: some View {
        HStack(spacing: 8) {
            Text("On hold")
                .font(.caption2.weight(.medium))
                .foregroundStyle(WorkspaceStyle.warning)
                .padding(.horizontal, 6)
                .padding(.vertical, 2)
                .background(WorkspaceStyle.warning.opacity(0.14), in: Capsule())
            Text(reason)
                .font(.caption)
                .foregroundStyle(WorkspaceStyle.mutedText)
                .lineLimit(1)
        }
        .accessibilityElement(children: .combine)
    }
}
