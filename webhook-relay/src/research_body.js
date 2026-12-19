// The eBay image-search request is mostly one base64 JPEG/PNG (~10 MB).
// Parse its small JSON envelope and validate the image incrementally over
// bytes, then stream the image bytes upstream, so the image is never decoded
// into a JS string or re-serialized with JSON.stringify.

const encoder = new TextEncoder();
const decoder = new TextDecoder();
const IMAGE_PREFIX = encoder.encode('{"image":"');
const IMAGE_SUFFIX = encoder.encode('"}');
const MAX_IMAGE_CHARS = 11_000_000;
const STREAM_CHUNK_BYTES = 64 * 1024;

function isSpace(byte) {
  return byte === 0x20 || byte === 0x0a || byte === 0x0d || byte === 0x09;
}

function skipSpace(bytes, index) {
  let i = index;
  while (i < bytes.length && isSpace(bytes[i])) i += 1;
  return i;
}

function skipString(bytes, index) {
  let i = index + 1;
  while (i < bytes.length) {
    const byte = bytes[i];
    if (byte === 0x22) return i + 1;
    if (byte === 0x5c) {
      i += 2;
      continue;
    }
    if (byte < 0x20) throw new SyntaxError("control character in string");
    i += 1;
  }
  throw new SyntaxError("unterminated string");
}

function skipValue(bytes, index) {
  const byte = bytes[index];
  if (byte === 0x22) return skipString(bytes, index);
  if (byte === 0x7b || byte === 0x5b) {
    const close = byte === 0x7b ? 0x7d : 0x5d;
    let depth = 0;
    let i = index;
    while (i < bytes.length) {
      const current = bytes[i];
      if (current === 0x22) {
        i = skipString(bytes, i);
        continue;
      }
      if (current === 0x7b || current === 0x5b) depth += 1;
      else if (current === 0x7d || current === 0x5d) {
        depth -= 1;
        if (depth === 0) {
          if (current !== close) throw new SyntaxError("mismatched container");
          return i + 1;
        }
      }
      i += 1;
    }
    throw new SyntaxError("unterminated container");
  }
  let i = index;
  while (i < bytes.length && ![0x2c, 0x7d, 0x5d].includes(bytes[i]) && !isSpace(bytes[i])) i += 1;
  if (i === index) throw new SyntaxError("missing value");
  return i;
}

function decodeKey(bytes, start, end) {
  // The opening and closing quotes are included in the range.
  return JSON.parse(decoder.decode(bytes.subarray(start, end)));
}

/**
 * Find the top-level `image` string value and return its byte range, without
 * decoding or copying the image. Returns null when the body has no such key.
 */
export function findResearchImage(bytes) {
  let i = skipSpace(bytes, 0);
  if (bytes[i] !== 0x7b) throw new SyntaxError("body must be a JSON object");
  i = skipSpace(bytes, i + 1);
  let found = null;
  let imageSeen = false;
  while (i < bytes.length && bytes[i] !== 0x7d) {
    if (bytes[i] !== 0x22) throw new SyntaxError("expected key");
    const keyStart = i;
    const keyEnd = skipString(bytes, i);
    const key = decodeKey(bytes, keyStart, keyEnd);
    i = skipSpace(bytes, keyEnd);
    if (bytes[i] !== 0x3a) throw new SyntaxError("expected colon");
    i = skipSpace(bytes, i + 1);
    if (key === "image") {
      if (imageSeen) throw new SyntaxError("duplicate image key");
      imageSeen = true;
      if (bytes[i] === 0x22) {
        const contentStart = i + 1;
        const contentEnd = skipString(bytes, i) - 1;
        found = { contentStart, contentEnd };
        i = contentEnd + 1;
      } else {
        i = skipValue(bytes, i);
      }
    } else {
      i = skipValue(bytes, i);
    }
    i = skipSpace(bytes, i);
    if (bytes[i] === 0x2c) {
      i = skipSpace(bytes, i + 1);
      continue;
    }
    break;
  }
  if (bytes[i] !== 0x7d) throw new SyntaxError("expected close");
  i = skipSpace(bytes, i + 1);
  if (i !== bytes.length) throw new SyntaxError("trailing data");
  return found;
}

function hexValue(byte) {
  if (byte >= 0x30 && byte <= 0x39) return byte - 0x30;
  if (byte >= 0x41 && byte <= 0x46) return byte - 0x41 + 10;
  if (byte >= 0x61 && byte <= 0x66) return byte - 0x61 + 10;
  return -1;
}

/**
 * Validate the base64 value of a JSON string's content bytes without decoding
 * it into a full JS string. Escaped `\/` and base64 `\uXXXX` characters are
 * accepted, matching JSON.parse + regex on the decoded value.
 */
export function isValidBase64Bytes(bytes) {
  if (!bytes || bytes.length === 0) return false;
  let baseChars = 0;
  let padding = 0;
  let decodedChars = 0;
  const consume = (byte) => {
    decodedChars += 1;
    if (decodedChars > MAX_IMAGE_CHARS) return false;
    if (byte === 0x3d) {
      padding += 1;
      return padding <= 2;
    }
    if (padding > 0) return false;
    const alpha = (byte >= 0x41 && byte <= 0x5a) || (byte >= 0x61 && byte <= 0x7a)
      || (byte >= 0x30 && byte <= 0x39);
    if (!alpha && byte !== 0x2b && byte !== 0x2f) return false;
    baseChars += 1;
    return true;
  };
  let i = 0;
  while (i < bytes.length) {
    const byte = bytes[i];
    if (byte !== 0x5c) {
      if (!consume(byte)) return false;
      i += 1;
      continue;
    }
    const escape = bytes[i + 1];
    if (escape === 0x2f) {
      if (!consume(0x2f)) return false;
      i += 2;
      continue;
    }
    if (escape !== 0x75) return false;
    const digits = bytes.subarray(i + 2, i + 6);
    if (digits.length !== 4) return false;
    let code = 0;
    for (const digit of digits) {
      const value = hexValue(digit);
      if (value < 0) return false;
      code = (code << 4) | value;
    }
    if (code > 0x7f || !consume(code)) return false;
    i += 6;
  }
  return baseChars > 0;
}

export function parseResearchBody(bytes) {
  const range = findResearchImage(bytes);
  if (!range) {
    return { input: JSON.parse(decoder.decode(bytes)), imageBytes: null };
  }
  // Leave an empty string in place of the image so JSON.parse validates the
  // small envelope without materializing the image string.
  const head = decoder.decode(bytes.subarray(0, range.contentStart));
  const tail = decoder.decode(bytes.subarray(range.contentEnd));
  const input = JSON.parse(head + tail);
  const imageBytes = bytes.subarray(range.contentStart, range.contentEnd);
  return { input, imageBytes };
}

/** The upstream eBay JSON body as a stream sharing the already-read image bytes. */
export function imageRequestBody(imageBytes) {
  const length = IMAGE_PREFIX.length + imageBytes.length + IMAGE_SUFFIX.length;
  let phase = 0;
  let offset = 0;
  const body = new ReadableStream({
    pull(controller) {
      if (phase === 0) {
        controller.enqueue(IMAGE_PREFIX);
        phase = 1;
        return;
      }
      if (phase === 1 && offset < imageBytes.length) {
        const end = Math.min(offset + STREAM_CHUNK_BYTES, imageBytes.length);
        controller.enqueue(imageBytes.subarray(offset, end));
        offset = end;
        return;
      }
      phase = 2;
      controller.enqueue(IMAGE_SUFFIX);
      controller.close();
    },
  });
  return { body, length };
}
