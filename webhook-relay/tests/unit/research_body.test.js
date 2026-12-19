import assert from "node:assert/strict";
import { test } from "node:test";

import {
  imageRequestBody,
  isValidBase64Bytes,
  parseResearchBody,
} from "../../src/research_body.js";

const encode = (value) => new TextEncoder().encode(JSON.stringify(value));

test("extracts the image bytes as a view without decoding the image string", () => {
  const image = "A".repeat(4_000_000);
  const bytes = encode({ operation: "image", params: { limit: "25" }, image });
  const originalDecode = TextDecoder.prototype.decode;
  let decodedBytes = 0;
  TextDecoder.prototype.decode = function decode(input, ...rest) {
    if (input?.byteLength !== undefined) decodedBytes += input.byteLength;
    return originalDecode.call(this, input, ...rest);
  };
  try {
    const parsed = parseResearchBody(bytes);
    assert.deepEqual(parsed.input, { operation: "image", params: { limit: "25" }, image: "" });
    assert.equal(parsed.imageBytes.length, image.length);
    assert.equal(parsed.imageBytes.buffer, bytes.buffer);
    assert.equal(parsed.imageBytes.byteOffset, bytes.byteOffset + bytes.length - image.length - 2);
    assert.ok(decodedBytes < 1024, `decoded ${decodedBytes} bytes, expected only the envelope`);
  } finally {
    TextDecoder.prototype.decode = originalDecode;
  }
});

test("accepts the image key in any position and whitespace around fields", () => {
  const bytes = new TextEncoder().encode(' { "image" : "AQIDBA==" , "operation" : "image" } ');
  const parsed = parseResearchBody(bytes);
  assert.equal(parsed.input.operation, "image");
  assert.equal(parsed.input.image, "");
  assert.equal(new TextDecoder().decode(parsed.imageBytes), "AQIDBA==");
});

test("validates base64 incrementally over the byte view", () => {
  const valid = (value) => isValidBase64Bytes(new TextEncoder().encode(value));
  assert.equal(valid("AQIDBA=="), true);
  assert.equal(valid("A"), true);
  assert.equal(valid("AQID\\/BA=="), true);
  assert.equal(valid("\\u0041QID"), true);
  assert.equal(valid(""), false);
  assert.equal(valid("AQ=D"), false);
  assert.equal(valid("AQID==="), false);
  assert.equal(valid("AQID\n"), false);
  assert.equal(valid("AQID\\n"), false);
  assert.equal(valid("\\u00"), false);
  assert.equal(valid("AQ+ /"), false);
  assert.equal(valid("A".repeat(11_000_001)), false);
});

test("streams the upstream JSON body in chunks around the shared image view", async () => {
  const image = new TextEncoder().encode("A".repeat(70_000));
  const { body, length } = imageRequestBody(image);
  const forwarded = new Uint8Array(await new Response(body).arrayBuffer());
  assert.equal(forwarded.length, length);
  assert.equal(new TextDecoder().decode(forwarded.subarray(0, 10)), '{"image":"');
  assert.equal(new TextDecoder().decode(forwarded.subarray(length - 2)), '"}');
  assert.equal(forwarded.subarray(10, 10 + 70_000).every((byte) => byte === 0x41), true);
});

test("rejects a malformed envelope or duplicate image key", () => {
  assert.throws(() => parseResearchBody(new TextEncoder().encode('{"image":"AQID"')));
  assert.throws(() => parseResearchBody(new TextEncoder().encode("[]")));
  assert.throws(() => parseResearchBody(new TextEncoder().encode('{"image":"AQID","image":"AAAA"}')));
});

test("accepts escaped slash inside the image string and keeps its raw bytes for forwarding", () => {
  const parsed = parseResearchBody(new TextEncoder().encode('{"operation":"image","image":"AQID\\/BA=="}'));
  assert.equal(parsed.input.image, "");
  assert.equal(new TextDecoder().decode(parsed.imageBytes), "AQID\\/BA==");
  assert.equal(isValidBase64Bytes(parsed.imageBytes), true);
});
