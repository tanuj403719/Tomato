/**
 * Creates a random UUID (version 4).
 *
 * `crypto.randomUUID()` does the same but exists only on HTTPS and localhost. A phone that opens
 * the demonstration through the local network has neither, so we build it ourselves.
 */
export function createUuid(): string {
  const bytes = Array.from(crypto.getRandomValues(new Uint8Array(16)), (byte, index) => {
    // The standard reserves these bits for the version (4) and the variant.
    if (index === 6) return (byte & 0x0f) | 0x40;
    if (index === 8) return (byte & 0x3f) | 0x80;
    return byte;
  });
  const hex = bytes.map((byte) => byte.toString(16).padStart(2, "0")).join("");
  return hex.replace(/^(.{8})(.{4})(.{4})(.{4})(.{12})$/, "$1-$2-$3-$4-$5");
}
