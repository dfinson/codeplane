/** Which artifacts the in-app viewer can render, shared by every place that opens it. */

export interface ArtifactKind {
  name: string;
  mimeType: string;
  sizeBytes?: number;
}

const PREVIEWABLE_MIMES = new Set([
  "text/plain",
  "text/markdown",
  "text/html",
  "text/csv",
  "application/json",
]);

export const IMAGE_MIMES = new Set([
  "image/png",
  "image/jpeg",
  "image/gif",
  "image/webp",
  "image/svg+xml",
  "image/bmp",
  "image/x-icon",
  "image/avif",
]);

export const VIDEO_MIMES = new Set([
  "video/mp4",
  "video/webm",
  "video/ogg",
]);

export const PDF_MIME = "application/pdf";

// Mirrors the server's inline HTML types: anything else is sent as an attachment.
const HTML_MIMES = new Set(["text/html", "application/xhtml+xml"]);

export const MAX_TEXT_PREVIEW_BYTES = 512 * 1024;

export function isHtmlArtifact(a: Pick<ArtifactKind, "mimeType">): boolean {
  return HTML_MIMES.has(a.mimeType.split(";")[0]!.trim().toLowerCase());
}

export function isMediaPreviewable(a: Pick<ArtifactKind, "mimeType">): boolean {
  return IMAGE_MIMES.has(a.mimeType) || VIDEO_MIMES.has(a.mimeType) || a.mimeType === PDF_MIME;
}

/** Text previews load the whole file, so large text files download instead. A
 *  link from an agent has no known size and is treated as small. */
export function isPreviewable(a: Pick<ArtifactKind, "mimeType" | "sizeBytes">): boolean {
  if (isHtmlArtifact(a) || isMediaPreviewable(a)) return true;
  return PREVIEWABLE_MIMES.has(a.mimeType) && (a.sizeBytes ?? 0) < MAX_TEXT_PREVIEW_BYTES;
}

const MIME_BY_EXTENSION: Record<string, string> = {
  md: "text/markdown",
  markdown: "text/markdown",
  txt: "text/plain",
  log: "text/plain",
  html: "text/html",
  htm: "text/html",
  csv: "text/csv",
  json: "application/json",
  png: "image/png",
  jpg: "image/jpeg",
  jpeg: "image/jpeg",
  gif: "image/gif",
  webp: "image/webp",
  svg: "image/svg+xml",
  avif: "image/avif",
  pdf: PDF_MIME,
  mp4: "video/mp4",
  webm: "video/webm",
};

/** Best guess at a viewable type from a file name, or null when it has none. */
export function mimeTypeFromName(name: string): string | null {
  const match = /\.([A-Za-z0-9]+)$/.exec(name.trim());
  return match ? MIME_BY_EXTENSION[match[1]!.toLowerCase()] ?? null : null;
}
