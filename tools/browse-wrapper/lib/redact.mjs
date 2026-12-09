// Redaction and a tiny stderr logger. Nothing here logs a raw session id, a
// `_meta` envelope, tool arguments, handoff text or an environment value.

const SENSITIVE_KEY = /(TOKEN|SECRET|PASSWORD|PASSWD|AUTHORIZATION|COOKIE)/i;

export function createRedactor(env = process.env) {
  const secrets = [];
  for (const [key, value] of Object.entries(env)) {
    if (!SENSITIVE_KEY.test(key) || typeof value !== "string") continue;
    const trimmed = value.trim();
    if (trimmed.length >= 4) secrets.push(trimmed);
  }
  // Longest first, so a token that contains another token is removed whole.
  secrets.sort((a, b) => b.length - a.length);
  return (text) => {
    let out = String(text ?? "");
    for (const secret of secrets) out = out.split(secret).join("[redacted]");
    out = out.replace(/Bearer\s+[A-Za-z0-9._~+/=-]+/gi, "Bearer [redacted]");
    out = out.replace(/([?&](?:token|access_token|auth|key|password)=)[^&\s]+/gi, "$1[redacted]");
    return out;
  };
}

function enabled(env) {
  const value = (env.BROWSE_WRAPPER_LOG ?? "1").trim().toLowerCase();
  return !["0", "off", "false", "no"].includes(value);
}

export function createLogger(env = process.env) {
  const redact = createRedactor(env);
  const on = enabled(env);
  const emit = (level, message, fields) => {
    if (!on) return;
    let suffix = "";
    if (fields && Object.keys(fields).length > 0) {
      try {
        suffix = ` ${JSON.stringify(fields)}`;
      } catch {
        suffix = "";
      }
    }
    process.stderr.write(redact(`[browse-wrapper] ${level} ${message}${suffix}\n`));
  };
  return {
    info: (message, fields) => emit("info", message, fields),
    warn: (message, fields) => emit("warn", message, fields),
    error: (message, fields) => emit("error", message, fields),
    /** Child stderr, already reduced to one line. */
    child: (line) => emit("child", String(line)),
  };
}
