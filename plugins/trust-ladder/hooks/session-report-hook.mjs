#!/usr/bin/env node
import path from "node:path";
import { fileURLToPath } from "node:url";
import { handleReport } from "../lib/session-report.mjs";

async function main() {
  let raw = "";
  for await (const chunk of process.stdin) raw += chunk;
  await handleReport(process.argv[2], raw.trim() ? JSON.parse(raw) : {});
}

if (process.argv[1] && fileURLToPath(import.meta.url) === path.resolve(process.argv[1])) {
  main().then(
    () => process.exit(0),
    () => process.exit(0),
  );
}
