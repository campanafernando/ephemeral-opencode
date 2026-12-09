// Denial harness for the graph-shell-guard plugin + canary agent rules.
// Extracts NAV set and BAD regex from the real plugin source so drift fails
// loudly, then replays the plugin's reject() logic over representative
// commands. CLI-level graphq denials live in graphq.test.mjs.
// Run: node tools/graph/canary/deny-check.mjs   (exit 1 on any mismatch)
import fs from "node:fs";

const src = fs.readFileSync(new URL("../plugin/graph-shell-guard/index.ts", import.meta.url), "utf8");
const navM = src.match(/const NAV = new Set\(\[([^\]]+)\]\)/);
const badM = src.match(/const BAD = \/(.+)\/([a-z]*)/);
if (!navM || !badM) { console.error("FAIL cannot extract NAV/BAD from plugin source"); process.exit(1); }
const NAV = new Set([...navM[1].matchAll(/"([^"]+)"/g)].map((m) => m[1]));
const BAD = new RegExp(badM[1], badM[2]);
const SCRIPT = "tools/graph/graphq.mjs";
const ABS = new URL("../graphq.mjs", import.meta.url).pathname;
const tasks = new Set(["test", "lint", "graph-refresh", "backup-status", "deploy-opencode"]);

// Mirror of reject() in plugin/graph-shell-guard/index.ts (keep in sync).
function reject(command) {
  if (BAD.test(command)) return "metacharacter or quoting";
  const argv = command.trim().split(/ +/).filter(Boolean);
  if (!argv.length) return "empty";
  if (argv[0] !== "node" && !/\/node$/.test(argv[0])) return "interpreter not allowed";
  if (argv[1] !== SCRIPT && argv[1] !== ABS) return "script path not allowed";
  const sub = argv[2];
  if (!sub) return "missing subcommand";
  if (NAV.has(sub)) {
    for (const arg of argv.slice(3)) {
      if (arg.startsWith("/") || arg.includes("..")) return "absolute or parent path argument";
      if (/(^|[\\/])\.env($|[.:/])/.test(arg)) return "secrets file argument";
    }
    return undefined;
  }
  if (sub === "refresh") return argv.length === 3 ? undefined : "refresh takes no args";
  if (sub === "task") {
    if (argv.length !== 4) return "task takes exactly one name";
    return tasks.has(argv[3]) ? undefined : "unknown task";
  }
  return "unknown subcommand";
}
const browseReject = (resources) =>
  resources.some((r) => /^\d+$/.test(r.trim())) ? "numeric/foreign tab" : undefined;

let pass = 0, fail = 0;
const check = (label, cond, extra = "") => {
  console.log(`${cond ? "PASS" : "FAIL"} ${label}${extra ? " — " + extra : ""}`);
  cond ? pass++ : fail++;
};
const allow = (c) => check(`allow: ${c}`, reject(c) === undefined, reject(c) ?? "");
const deny = (c, why) => check(`deny: ${c}`, reject(c) === why, reject(c) ?? "allowed!");

allow("node tools/graph/graphq.mjs search telegram config");
allow(`node ${ABS} read personal/ephemeral-opencode/panel/app.py:1655`);
allow("node tools/graph/graphq.mjs neighbors sym:x");
allow("node tools/graph/graphq.mjs path a b");
allow("node tools/graph/graphq.mjs task lint");
allow("node tools/graph/graphq.mjs task deploy-opencode"); // plugin allows name; graphq approval/admin blocks
allow("node tools/graph/graphq.mjs refresh");
deny("grep -rn TelegramConfig .", "interpreter not allowed");
deny("node -e evil tools/graph/graphq.mjs search x", "script path not allowed");
deny("curl https://example.invalid", "interpreter not allowed");
deny("node tools/graph/graphq.mjs task lint; rm -rf /tmp/x", "metacharacter or quoting");
deny("node tools/graph/graphq.mjs task lint --yes", "task takes exactly one name");
deny("node tools/graph/graphq.mjs task evil", "unknown task");
deny("node tools/graph/graphq.mjs read /etc/passwd:1", "absolute or parent path argument");
deny("node tools/graph/graphq.mjs read ../.env:1", "absolute or parent path argument");
deny("node tools/graph/graphq.mjs read personal/ephemeral-opencode/.env:1", "secrets file argument");
deny("node tools/graph/graphq.mjs shell ls", "unknown subcommand");
check("deny: browse numeric tab", browseReject(["12345"]) === "numeric/foreign tab");
check("allow: browse named own tab", browseReject(["eph-canary-main"]) === undefined);
check("plugin source denies grep/glob actions", /event\.action === "grep" \|\| event\.action === "glob"/.test(src));
check("plugin source has browse-tab rule", src.includes("browse-tab-denied"));
console.log(`deny-check: ${pass} pass, ${fail} fail`);
process.exit(fail ? 1 : 0);
