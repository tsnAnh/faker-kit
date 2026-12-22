import fs from "node:fs";
import os from "node:os";
import path from "node:path";

const STATE_TTL_MS = 7 * 24 * 60 * 60 * 1000;
const SEND_TIMEOUT_MS = 4000;
const CLOSING_TRIES = 11;
const TRY_AGAIN_MS = 10_000;
const BEAT_EVERY_MS = 5 * 60 * 1000;
const SUMMARY_CHARS = 12_000;
const TRANSCRIPT_HEAD_BYTES = 1024 * 1024;
const BOT = "[a-z0-9][a-z0-9_-]{0,63}";
const SESSION_URL = `https://[a-z0-9.-]+\\.[a-z]{2,}(?::[0-9]{1,5})?/p/(?<bot>${BOT})/webhooks/\\k<bot>-session`;
const TOKEN = "X-Gitlab-Token: (?<token>[0-9a-f]{64})";
const FIELDS = " -d 'unit=(?<unit>[a-z0-9][a-z0-9-]{0,63})&launch=(?<launch>[0-9a-f]{16})&key=(?<key>[0-9a-f]{32})&state=STATE'";
const CLOUD_COMMAND = new RegExp(`curl -sS -m 20 --retry 3 '(?<url>${SESSION_URL})' -H '${TOKEN}'${FIELDS}`, "g");
const MAC_COMMAND = new RegExp(`curl -K \\\\?"\\$HOME/\\.config/faker-kit/session-(?<linked>${BOT})\\.curl\\\\?"${FIELDS}`, "g");
const LINK = new RegExp(`^url = "(?<url>${SESSION_URL})"\\nheader = "${TOKEN}"\\n`);

export function parseStatusCommand(text) {
  if (typeof text !== "string") return null;
  const found = [CLOUD_COMMAND, MAC_COMMAND].flatMap((shape) => [...text.matchAll(shape)]).sort((a, b) => a.index - b.index).at(-1);
  if (!found) return null;
  const { url, token, linked, unit, launch, key } = found.groups;
  return linked ? { linked, unit, launch, key } : { url, token, unit, launch, key };
}

function destination(config, home = os.homedir()) {
  if (!config.linked) return config;
  const found = LINK.exec(fs.readFileSync(path.join(home, ".config", "faker-kit", `session-${config.linked}.curl`), "utf8"));
  if (found?.groups.bot !== config.linked) throw new Error("this Mac is not linked for that project bot");
  return found.groups;
}

export function reportsDir(env = process.env) {
  return path.join(env.CLAUDE_PLUGIN_DATA || path.join(os.tmpdir(), "faker-kit"), "reports");
}

function sessionFile(dir, sessionId, kind) {
  return path.join(dir, `${String(sessionId || "default").replace(/[^A-Za-z0-9_.-]/g, "_")}.${kind}`);
}

const stateFile = (dir, sessionId) => sessionFile(dir, sessionId, "json");
const beatFile = (dir, sessionId) => sessionFile(dir, sessionId, "beat");
const unheardFile = (dir, sessionId) => sessionFile(dir, sessionId, "unheard");

function createdStamp(file) {
  try {
    fs.writeFileSync(file, "", { flag: "wx", mode: 0o600 });
    return true;
  } catch (err) {
    if (err.code === "EEXIST") return false;
    throw err;
  }
}

function claimBeat(file, now) {
  if (createdStamp(file)) return true;
  const stale = (name) => now - fs.statSync(name).mtimeMs >= BEAT_EVERY_MS;
  if (!stale(file)) return false;
  const taken = `${file}.${process.pid}`;
  fs.renameSync(file, taken);
  if (!stale(taken)) {
    fs.renameSync(taken, file);
    return false;
  }
  fs.rmSync(taken, { force: true });
  return createdStamp(file);
}

export function loadReporting(dir, sessionId) {
  try {
    return parseStatusCommand(`${JSON.parse(fs.readFileSync(stateFile(dir, sessionId), "utf8")).command}`);
  } catch {
    return null;
  }
}

export function saveReporting(dir, sessionId, config) {
  fs.mkdirSync(dir, { recursive: true, mode: 0o700 });
  const target = config.linked ? `curl -K "$HOME/.config/faker-kit/session-${config.linked}.curl"` : `curl -sS -m 20 --retry 3 '${config.url}' -H 'X-Gitlab-Token: ${config.token}'`;
  const command = `${target} -d 'unit=${config.unit}&launch=${config.launch}&key=${config.key}&state=STATE'`;
  fs.writeFileSync(stateFile(dir, sessionId), `${JSON.stringify({ command })}\n`, { mode: 0o600 });
}

export function reportingFromTranscript(file) {
  let handle;
  try {
    handle = fs.openSync(file, "r");
    const head = Buffer.alloc(TRANSCRIPT_HEAD_BYTES);
    const lines = head.toString("utf8", 0, fs.readSync(handle, head, 0, head.length, 0)).split("\n");
    return lines.map(parseStatusCommand).find(Boolean) ?? null;
  } catch {
    return null;
  } finally {
    if (handle !== undefined) fs.closeSync(handle);
  }
}

export function pruneReporting(dir, now = Date.now()) {
  if (!fs.existsSync(dir)) return;
  for (const name of fs.readdirSync(dir)) {
    const file = path.join(dir, name);
    if (!fs.existsSync(file) || fs.statSync(file).mtimeMs >= now - STATE_TTL_MS) continue;
    fs.rmSync(file, { force: true });
    if (name.endsWith(".json")) for (const kind of [".beat", ".unheard"]) fs.rmSync(file.replace(/\.json$/, kind), { force: true });
  }
}

const downForNow = (answer) => answer?.status === 408 || answer?.status === 429 || answer?.status >= 500;
const pause = (ms) => new Promise((done) => setTimeout(done, ms));

export async function sendReport(config, state, post = fetch, summary = "", beat = false, tries = 1, wait = pause) {
  const body = new URLSearchParams({ unit: config.unit, launch: config.launch, key: config.key, state, note: "", ...(summary && { summary }), ...(beat && { beat: "1" }) });
  const { url, token } = destination(config);
  for (let left = tries - 1; ; left -= 1) {
    const answer = await post(url, {
      method: "POST",
      headers: { "X-Gitlab-Token": token, "Content-Type": "application/x-www-form-urlencoded" },
      body,
      redirect: "error",
      signal: AbortSignal.timeout(SEND_TIMEOUT_MS),
    }).catch(() => ({ status: 503 }));
    if (!downForNow(answer)) return true;
    if (left === 0) return false;
    await wait(TRY_AGAIN_MS);
  }
}

export function closingMessage(input) {
  const text = typeof input.last_assistant_message === "string" ? input.last_assistant_message.trim() : "";
  return text.slice(0, SUMMARY_CHARS);
}

export function stopState(input) {
  const busy = (list) => Array.isArray(list) && list.length > 0;
  return busy(input.background_tasks) || busy(input.session_crons) ? "working" : "idle";
}

export async function handleReport(event, input, { dir = reportsDir(), post, wait } = {}) {
  if (event === "user-prompt-submit") {
    const stored = loadReporting(dir, input.session_id);
    const config = stored ?? parseStatusCommand(input.prompt);
    if (config && !stored) {
      pruneReporting(dir);
      saveReporting(dir, input.session_id, config);
    }
    if (config) await sendReport(config, "working", post);
    return;
  }
  if (event === "beat") {
    const config = loadReporting(dir, input.session_id);
    if (config && claimBeat(beatFile(dir, input.session_id), Date.now())) await sendReport(config, "working", post, "", true);
    return;
  }
  if (event === "stop") {
    const stored = loadReporting(dir, input.session_id);
    const config = stored ?? reportingFromTranscript(input.transcript_path);
    if (config && !stored) saveReporting(dir, input.session_id, config);
    const state = stopState(input);
    if (!config) return;
    if (state !== "idle") return void (await sendReport(config, state, post));
    const unheard = unheardFile(dir, input.session_id);
    const heard = await sendReport(config, state, post, closingMessage(input), false, fs.existsSync(unheard) ? 1 : CLOSING_TRIES, wait);
    if (heard) fs.rmSync(unheard, { force: true });
    else fs.writeFileSync(unheard, "", { mode: 0o600 });
  }
}
