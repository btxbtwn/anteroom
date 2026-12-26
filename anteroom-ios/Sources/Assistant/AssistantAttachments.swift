import PhotosUI
import SwiftUI

struct AssistantAttachmentStrip: View {
    @Binding var attachments: [ChatAttachment]

    var body: some View {
        if !attachments.isEmpty {
            ScrollView(.horizontal, showsIndicators: false) {
                HStack(spacing: 8) {
                    ForEach(attachments) { attachment in
                        ZStack(alignment: .topTrailing) {
                            if let image = UIImage(data: attachment.preview) {
                                Image(uiImage: image).resizable().scaledToFill()
                                    .frame(width: 56, height: 56).clipShape(RoundedRectangle(cornerRadius: 6))
                            }
                            Button("Remove image", systemImage: "xmark.circle.fill") {
                                attachments.removeAll { $0.id == attachment.id }
                            }
                            .labelStyle(.iconOnly)
                            .foregroundStyle(.white, .black.opacity(0.6))
                            .frame(width: 32, height: 32)
                        }
                    }
                }
            }
        }
    }
}

struct AssistantPhotoPicker: View {
    @Binding var attachments: [ChatAttachment]
    @Binding var error: String?
    @State private var picked: [PhotosPickerItem] = []

    var body: some View {
        PhotosPicker(selection: $picked, maxSelectionCount: max(1, 6 - attachments.count), matching: .images) {
            Image(systemName: "paperclip").foregroundStyle(WorkspaceStyle.mutedText)
        }
        .frame(minWidth: 44, minHeight: 44)
        .disabled(attachments.count >= 6)
        .accessibilityLabel("Attach images, \(attachments.count) of 6")
        .onChange(of: picked) { _, items in
            guard !items.isEmpty else { return }
            picked = []
            Task {
                for item in items {
                    if let data = try? await item.loadTransferable(type: Data.self) { await attach(data) }
                }
            }
        }
    }

    private func attach(_ data: Data) async {
        guard attachments.count < 6 else { return }
        let prepared = await Task.detached(priority: .userInitiated) { () -> (Data, Data)? in
            guard let jpeg = PhotoPreparer.jpeg(from: data),
                  let thumb = PhotoPreparer.thumbnail(from: jpeg, maxPixels: 160)?.jpegData(compressionQuality: 0.7) else { return nil }
            return (jpeg, thumb)
        }.value
        guard let (jpeg, thumb) = prepared else {
            error = "That image couldn't be opened."
            return
        }
        attachments.append(ChatAttachment(name: "image-\(attachments.count + 1).jpg",
                                          dataURL: "data:image/jpeg;base64," + jpeg.base64EncodedString(), preview: thumb))
    }
}
