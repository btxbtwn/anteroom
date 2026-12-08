export const CORRELATION_HEADER = "x-anteroom-correlation-id";
const CORRELATION_RE = /^[A-Za-z0-9][A-Za-z0-9._-]{5,63}$/;

export function sanitizeCorrelationId(raw) {
  if (typeof raw !== "string") return null;
  const trimmed = raw.trim();
  return CORRELATION_RE.test(trimmed) ? trimmed : null;
}

export function resolveCorrelationId(request, mintFn) {
  return (
    sanitizeCorrelationId(request.headers.get(CORRELATION_HEADER)) ??
    sanitizeCorrelationId(request.headers.get("x-request-id")) ??
    `corr-${mintFn(8)}`
  );
}

export function withCorrelationHeader(response, cid) {
  if (!response || response.status === 101 || response.headers.has(CORRELATION_HEADER)) {
    return response;
  }
  const headers = new Headers(response.headers);
  headers.set(CORRELATION_HEADER, cid);
  return new Response(response.body, {
    status: response.status,
    statusText: response.statusText,
    headers,
  });
}
