// Normalizes the link registry payload.
// Accepts the legacy plain-string format and the metadata object format.

function isoOrNull(value) {
  if (typeof value !== "string" || !value.trim()) return null;
  const time = Date.parse(value);
  if (!Number.isFinite(time)) return null;
  return new Date(time).toISOString();
}

export function normalizeLinkPayload(payload) {
  let candidate = payload;

  if (typeof candidate === "string") {
    const trimmed = candidate.trim();
    if (!trimmed) return null;
    if (trimmed.startsWith("{")) {
      try {
        candidate = JSON.parse(trimmed);
      } catch {
        candidate = { url: trimmed };
      }
    } else {
      candidate = { url: trimmed };
    }
  }

  if (!candidate || typeof candidate !== "object" || Array.isArray(candidate)) {
    return null;
  }

  if (candidate.url === undefined && candidate.link !== undefined) {
    return normalizeLinkPayload(candidate.link);
  }

  const rawUrl =
    typeof candidate.url === "string"
      ? candidate.url
      : typeof candidate.link === "string"
        ? candidate.link
        : "";
  const url = rawUrl.trim();
  if (!url || url.length > 2048 || /\s/.test(url)) return null;

  let parsedUrl;
  try {
    parsedUrl = new URL(url);
  } catch {
    return null;
  }
  if (parsedUrl.protocol !== "http:" && parsedUrl.protocol !== "https:") {
    return null;
  }
  if (parsedUrl.username || parsedUrl.password) return null;

  // The URL is authoritative: /auth/connect/ is always a one-time code and
  // anything else is the durable server base. Ignore contradictory metadata.
  const isPairing = url.includes("/auth/connect/");
  const kind = isPairing ? "pairing" : "server";

  return {
    url,
    kind,
    one_time: isPairing,
    created_at: isoOrNull(candidate.created_at),
    expires_at: isPairing ? isoOrNull(candidate.expires_at) : null,
  };
}
