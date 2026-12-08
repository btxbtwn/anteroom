import assert from "node:assert/strict";
import { createHmac, createSign, generateKeyPairSync } from "node:crypto";
import test from "node:test";

import fc from "fast-check";

import {
  ETSY_TOLERANCE_SECONDS,
  parseEbaySignatureHeader,
  timingSafeEqual,
  verifyEbaySignature,
  verifyEtsySignature,
} from "../../src/verify.js";

const SEED = 281401;

function flipOneBitInBase64(b64, byteIndex) {
  const buf = Buffer.from(b64, "base64");
  if (buf.length === 0) return "AA==";
  const idx = Math.abs(byteIndex) % buf.length;
  buf[idx] ^= 0x01;
  return buf.toString("base64");
}

function flipOneBitInDerSignature(b64, choice) {
  const buf = Buffer.from(b64, "base64");
  // DER ECDSA signature: 0x30 <seqLen> 0x02 <rLen> <r...> 0x02 <sLen> <s...>
  // Flip a bit inside the r or s integer bytes (skipping DER framing/leading 0x00 sign byte).
  let offset = 2;
  if (buf[1] & 0x80) offset += buf[1] & 0x7f;
  const valueIndices = [];
  for (let n = 0; n < 2; n += 1) {
    if (buf[offset] !== 0x02) break;
    const len = buf[offset + 1];
    const start = offset + 2 + (buf[offset + 2] === 0x00 && len > 1 ? 1 : 0);
    const end = offset + 2 + len;
    for (let i = start; i < end && i < buf.length; i += 1) valueIndices.push(i);
    offset = end;
  }
  const idx = valueIndices.length > 0 ? valueIndices[Math.abs(choice) % valueIndices.length] : buf.length - 1;
  buf[idx] ^= 0x01;
  return buf.toString("base64");
}

function etsySign(secretRawBytes, id, timestamp, rawBody) {
  return createHmac("sha256", secretRawBytes)
    .update(`${id}.${timestamp}.${rawBody}`)
    .digest("base64");
}

test("timingSafeEqual is reflexive, symmetric, and matches strict string equality", () => {
  fc.assert(
    fc.property(fc.string(), fc.string(), (a, b) => {
      assert.equal(timingSafeEqual(a, a), true);
      assert.equal(timingSafeEqual(a, b), timingSafeEqual(b, a));
      assert.equal(timingSafeEqual(a, b), a === b);
    }),
    { seed: SEED, numRuns: 300 },
  );
});

test("parseEbaySignatureHeader round-trips valid payloads and never throws on arbitrary input", () => {
  fc.assert(
    fc.property(
      fc.string({ minLength: 0, maxLength: 64 }),
      fc.string({ minLength: 0, maxLength: 128 }),
      fc.string({ minLength: 0, maxLength: 16 }),
      (kid, signature, alg) => {
        const payload = { alg, kid, signature, digest: "SHA1" };
        const header = Buffer.from(JSON.stringify(payload), "utf8").toString("base64");
        const parsed = parseEbaySignatureHeader(header);
        assert.deepEqual(parsed, payload);
      },
    ),
    { seed: SEED + 1, numRuns: 200 },
  );

  fc.assert(
    fc.property(
      fc.oneof(fc.string(), fc.constant(null), fc.constant(undefined), fc.constant("")),
      (garbage) => {
        const result = parseEbaySignatureHeader(garbage);
        if (result !== null) {
          assert.equal(typeof result.kid, "string");
          assert.equal(typeof result.signature, "string");
        }
      },
    ),
    { seed: SEED + 2, numRuns: 300 },
  );

  fc.assert(
    fc.property(
      fc.oneof(
        fc.jsonValue().filter((v) => v === null || typeof v !== "object" || Array.isArray(v)),
        fc.record({ kid: fc.integer(), signature: fc.string() }),
        fc.record({ kid: fc.string(), signature: fc.boolean() }),
      ),
      (badObj) => {
        const header = Buffer.from(JSON.stringify(badObj), "utf8").toString("base64");
        assert.equal(parseEbaySignatureHeader(header), null);
      },
    ),
    { seed: SEED + 3, numRuns: 150 },
  );
});

test("verifyEtsySignature accepts valid signatures, rejects 1-bit flips and stale timestamps, and never throws on malformed fields", async () => {
  const fixedNowMs = Date.UTC(2026, 10, 1, 12, 0, 0);
  const baseSec = Math.floor(fixedNowMs / 1000);

  await fc.assert(
    fc.asyncProperty(
      fc.uint8Array({ minLength: 16, maxLength: 64 }),
      fc.boolean(),
      fc.string({ minLength: 1, maxLength: 40 }).filter((s) => !s.includes(".")),
      fc.integer({ min: -ETSY_TOLERANCE_SECONDS, max: ETSY_TOLERANCE_SECONDS }),
      fc.string({ minLength: 0, maxLength: 200 }),
      fc.integer({ min: 0, max: 63 }),
      async (secretBytes, withPrefix, id, skewSec, rawBody, flipPos) => {
        const keyBuf = Buffer.from(secretBytes);
        const secret = (withPrefix ? "whsec_" : "") + keyBuf.toString("base64");
        const timestamp = String(baseSec + skewSec);
        const sig = etsySign(keyBuf, id, timestamp, rawBody);

        const ok = await verifyEtsySignature({
          id,
          timestamp,
          signatureHeader: `v1,${sig}`,
          rawBody,
          secret,
          now: fixedNowMs,
        });
        assert.equal(ok, true);

        // 1-bit flip in signature must be rejected.
        const flippedSig = flipOneBitInBase64(sig, flipPos);
        const badSig = await verifyEtsySignature({
          id,
          timestamp,
          signatureHeader: `v1,${flippedSig}`,
          rawBody,
          secret,
          now: fixedNowMs,
        });
        assert.equal(badSig, false);

        // Tampering with body must be rejected.
        const badBody = await verifyEtsySignature({
          id,
          timestamp,
          signatureHeader: `v1,${sig}`,
          rawBody: `${rawBody}!`,
          secret,
          now: fixedNowMs,
        });
        assert.equal(badBody, false);
      },
    ),
    { seed: SEED + 4, numRuns: 100 },
  );

  // Stale / far-future timestamps outside tolerance must be rejected.
  const secretBytes = Buffer.from("0123456789abcdef0123456789abcdef");
  const secret = `whsec_${secretBytes.toString("base64")}`;
  await fc.assert(
    fc.asyncProperty(
      fc.oneof(
        fc.integer({ min: -1_000_000, max: -(ETSY_TOLERANCE_SECONDS + 1) }),
        fc.integer({ min: ETSY_TOLERANCE_SECONDS + 1, max: 1_000_000 }),
      ),
      async (skewSec) => {
        const timestamp = String(baseSec + skewSec);
        const sig = etsySign(secretBytes, "msg_1", timestamp, "{}");
        const ok = await verifyEtsySignature({
          id: "msg_1",
          timestamp,
          signatureHeader: `v1,${sig}`,
          rawBody: "{}",
          secret,
          now: fixedNowMs,
        });
        assert.equal(ok, false);
      },
    ),
    { seed: SEED + 5, numRuns: 80 },
  );

  // Malformed untrusted inputs must never throw uncaught errors.
  await fc.assert(
    fc.asyncProperty(
      fc.oneof(fc.string(), fc.constant(null), fc.constant(undefined)),
      fc.oneof(fc.string(), fc.constant(null), fc.constant(String(baseSec))),
      fc.oneof(fc.string(), fc.constant(null)),
      fc.string(),
      async (id, timestamp, signatureHeader, rawBody) => {
        const result = await verifyEtsySignature({
          id,
          timestamp,
          signatureHeader,
          rawBody,
          secret,
          now: fixedNowMs,
        });
        assert.equal(typeof result, "boolean");
      },
    ),
    { seed: SEED + 6, numRuns: 150 },
  );
});

test("verifyEbaySignature round-trips across P-256 and P-384, rejects 1-bit flips, and never throws on malformed inputs", async () => {
  const keys = {
    prime256v1: generateKeyPairSync("ec", { namedCurve: "prime256v1" }),
    secp384r1: generateKeyPairSync("ec", { namedCurve: "secp384r1" }),
  };

  for (const [curveName, pair] of Object.entries(keys)) {
    const publicKeyPem = pair.publicKey.export({ type: "spki", format: "pem" });

    await fc.assert(
      fc.asyncProperty(
        fc.dictionary(fc.string({ minLength: 1, maxLength: 12 }), fc.oneof(fc.string({ maxLength: 30 }), fc.integer(), fc.boolean())),
        fc.boolean(),
        fc.integer({ min: 0, max: 127 }),
        async (payloadObj, prettyPrint, flipPos) => {
          const compact = JSON.stringify(payloadObj);
          const rawBody = prettyPrint ? JSON.stringify(payloadObj, null, 2) : compact;
          const signature = createSign("sha1").update(compact).sign(pair.privateKey, "base64");

          const ok = await verifyEbaySignature({ rawBody, signature, publicKeyPem });
          assert.equal(ok, true, `${curveName} valid signature should verify`);

          // Flipping a bit in the r/s integer payload of the DER signature must reject without throwing.
          const flippedSig = flipOneBitInDerSignature(signature, flipPos);
          const badSig = await verifyEbaySignature({ rawBody, signature: flippedSig, publicKeyPem });
          assert.equal(badSig, false, `${curveName} 1-bit flipped signature must reject`);

          // Mutating the JSON body must reject.
          const mutatedBody = JSON.stringify({ ...payloadObj, __tampered__: true });
          const badBody = await verifyEbaySignature({ rawBody: mutatedBody, signature, publicKeyPem });
          assert.equal(badBody, false, `${curveName} tampered body must reject`);
        },
      ),
      { seed: SEED + (curveName === "prime256v1" ? 7 : 8), numRuns: 40 },
    );

    // Malformed signature or rawBody strings must return false without throwing.
    await fc.assert(
      fc.asyncProperty(fc.string(), fc.string(), async (rawBody, signature) => {
        const result = await verifyEbaySignature({ rawBody, signature, publicKeyPem });
        assert.equal(typeof result, "boolean");
      }),
      { seed: SEED + (curveName === "prime256v1" ? 9 : 10), numRuns: 100 },
    );
  }
});
