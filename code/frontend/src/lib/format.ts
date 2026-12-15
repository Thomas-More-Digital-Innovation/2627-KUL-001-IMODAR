/** A file size in kB or MB, never rounding a non-empty file down to 0 kB. */
export function fileSize(bytes: number): string {
  return bytes > 1e6
    ? `${(bytes / 1e6).toFixed(1)} MB`
    : `${Math.max(1, Math.round(bytes / 1e3))} kB`;
}
