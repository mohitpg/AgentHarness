// Composer attachments. Each file uploads to POST /attachments as soon as it's
// attached, so its chip can confirm success; the message then carries the ids.

export type AttachmentStatus = 'uploading' | 'done' | 'error'

export interface Attachment {
  // Stable client-side id: the React key, and how an upload finds its chip.
  localId: string
  file: File
  // A local `data:` URI for the chip preview only (never sent).
  dataUri: string
  name: string
  status: AttachmentStatus
  // The server's attachment id, set once the upload succeeds.
  id?: string
  error?: string
}

// Read a File/Blob as a base64 data URI (for the local chip preview).
export function fileToDataUri(file: Blob): Promise<string> {
  return new Promise((resolve, reject) => {
    const reader = new FileReader()
    reader.onload = () => resolve(String(reader.result))
    reader.onerror = () => reject(reader.error ?? new Error('Failed to read image'))
    reader.readAsDataURL(file)
  })
}
