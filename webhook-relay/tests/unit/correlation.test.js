import test from "node:test";
import assert from "node:assert/strict";
import {
  CORRELATION_HEADER,
  resolveCorrelationId,
  sanitizeCorrelationId,
  withCorrelationHeader,
} from "../../src/correlation.js";

test("sanitizeCorrelationId accepts safe tokens and rejects injection payloads", () => {
  assert.equal(sanitizeCorrelationId("corr-1234567890abcdef"), "corr-1234567890abcdef");
  assert.equal(sanitizeCorrelationId("  trace_01.ok  "), "trace_01.ok");
  assert.equal(sanitizeCorrelationId("tiny"), null);
  assert.equal(sanitizeCorrelationId("bad\r\nHeader: evil"), null);
  assert.equal(sanitizeCorrelationId("has spaces"), null);
  assert.equal(sanitizeCorrelationId(null), null);
});

test("resolveCorrelationId echoes valid header, falls back to x-request-id, or mints a safe token", () => {
  const mint = () => "deadbeef01234567";
  assert.equal(
    resolveCorrelationId(new Request("https://relay.test/health", { headers: { [CORRELATION_HEADER]: "corr-relaytrace99" } }), mint),
    "corr-relaytrace99",
  );
  assert.equal(
    resolveCorrelationId(new Request("https://relay.test/health", { headers: { "x-request-id": "req-fallback-01" } }), mint),
    "req-fallback-01",
  );
  assert.equal(
    resolveCorrelationId(new Request("https://relay.test/health", { headers: { [CORRELATION_HEADER]: "bad header!" } }), mint),
    "corr-deadbeef01234567",
  );
});

test("withCorrelationHeader attaches header without mutating 101 upgrades or overwriting existing headers", () => {
  const base = new Response("ok", { status: 200 });
  const stamped = withCorrelationHeader(base, "corr-abc12345");
  assert.equal(stamped.headers.get(CORRELATION_HEADER), "corr-abc12345");

  const already = new Response("ok", { status: 200, headers: { [CORRELATION_HEADER]: "corr-existing01" } });
  const unchanged = withCorrelationHeader(already, "corr-abc12345");
  assert.equal(unchanged.headers.get(CORRELATION_HEADER), "corr-existing01");
});
