#!/usr/bin/env node
import { execFileSync } from "node:child_process";
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { globToRegExp } from "./glob.mjs";

const USAGE = `Usage: node scripts/agent-checks/text-budget.mjs [--config .agents/text-budget.json]
       node scripts/agent-checks/text-budget.mjs file --max <bytes> <path>

Cap the size of the text an agent loads on its own (AGENTS.md and the files it points to). Text that grew
past its cap fails the run: move the rule into a lint, type, or e2e step, or delete the text that
a check already enforces. Raising a cap needs the same justification in the pull request.

Config (.agents/text-budget.json):
  { "budgets": [ { "id": "root-agents", "files": ["AGENTS.md"], "maxBytes": 12000, "message": "..." } ] }

Each budget caps the total bytes of the tracked files its globs match.
`;

export function checkBudgets(repo, config) {
  const tracked = execFileSync("git", ["-C", repo, "ls-files", "-z"], { encoding: "utf8" }).split("\0").filter(Boolean);
  const problems = [];
  for (const budget of config.budgets ?? []) {
    const patterns = budget.files.map(globToRegExp);
    const matched = tracked.filter((file) => patterns.some((re) => re.test(file)) && fs.existsSync(path.join(repo, file)));
    const total = matched.reduce((sum, file) => sum + fs.statSync(path.join(repo, file)).size, 0);
    if (total > budget.maxBytes) problems.push(`${budget.id}: ${total} bytes over the ${budget.maxBytes} cap across ${matched.length} file(s). ${budget.message ?? ""}`.trim());
  }
  return problems;
}

function main() {
  const args = process.argv.slice(2);
  if (args.includes("-h") || args.includes("--help")) {
    process.stdout.write(USAGE);
    return;
  }
  if (args[0] === "file") {
    const max = Number(args[args.indexOf("--max") + 1]);
    const file = args.at(-1);
    if (!Number.isFinite(max) || !file || file === String(max)) {
      process.stderr.write(`file needs --max <bytes> and a path\n\n${USAGE}`);
      process.exit(2);
    }
    const size = fs.statSync(file).size;
    if (size > max) {
      process.stderr.write(`text-budget: ${size} bytes over the ${max} cap in ${file}\n`);
      process.exit(1);
    }
    process.stdout.write(`text-budget: ${size} bytes within ${max} in ${file}\n`);
    return;
  }
  const repo = execFileSync("git", ["rev-parse", "--show-toplevel"], { encoding: "utf8" }).trim();
  const configPath = args.includes("--config") ? args[args.indexOf("--config") + 1] : ".agents/text-budget.json";
  const problems = checkBudgets(repo, JSON.parse(fs.readFileSync(path.join(repo, configPath), "utf8")));
  if (problems.length) {
    process.stderr.write(`${problems.join("\n")}\n`);
    process.exit(1);
  }
  process.stdout.write("text-budget: every agent-facing text stays within its cap\n");
}

if (process.argv[1] && fileURLToPath(import.meta.url) === path.resolve(process.argv[1])) main();
