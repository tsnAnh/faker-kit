#!/usr/bin/env node
import { execFileSync } from "node:child_process";
import path from "node:path";
import { fileURLToPath } from "node:url";

const USAGE = `Usage: node scripts/agent-checks/no-unit-test-files.mjs
       node scripts/agent-checks/no-unit-test-files.mjs file <path>

The kit has no unit tests; its proof is the e2e steps in hermes/e2e and scripts/e2e. Fail when a tracked
file outside the vendored plugins is named like a unit test (test_*.py, *_test.py, *.test.*, *.spec.*) or sits in
a tests/ folder. "file" checks one path, tracked or not, for the rule fixtures.
`;

const SKIP = [/^hermes\/vendor\//, /^plugins\/(?!trust-ladder\/)/, /^\.agents\/rule-fixtures\//];
const TEST_NAME = /(^|\/)(test_[^/]*\.py|[^/]*_test\.py|[^/]*\.(test|spec)\.[cm]?[jt]sx?|tests?\/[^/]*\.(py|[cm]?[jt]s))$/;

export const isTestFile = (file) => TEST_NAME.test(file);

function main() {
  const args = process.argv.slice(2);
  if (args.includes("-h") || args.includes("--help")) {
    process.stdout.write(USAGE);
    return;
  }
  if (args[0] === "file") {
    if (!args[1]) {
      process.stderr.write(USAGE);
      process.exit(2);
    }
    const name = path.basename(args[1]).replace(/^bad-|^good-/, "");
    const bad = isTestFile(name) || isTestFile(args[1].replace(/^.*rule-fixtures\/[^/]+\//, ""));
    if (bad) process.stderr.write(`no-unit-test-files: ${args[1]} is named like a unit test. Add an e2e step that drives the real entry point instead.\n`);
    process.exit(bad ? 1 : 0);
  }
  const tracked = execFileSync("git", ["ls-files", "-z"], { encoding: "utf8" }).split("\0").filter(Boolean);
  const found = tracked.filter((f) => !SKIP.some((re) => re.test(f)) && isTestFile(f));
  if (found.length) {
    process.stderr.write(`no-unit-test-files: ${found.join(", ")} named like a unit test. The kit has no unit tests; add an e2e step that drives the real entry point instead.\n`);
    process.exit(1);
  }
  process.stdout.write("no-unit-test-files: no unit-test file outside the vendored plugins\n");
}

if (process.argv[1] && fileURLToPath(import.meta.url) === path.resolve(process.argv[1])) main();
