// Runs every browser test in this folder against a running server and prints one summary.
// Configure the server with the environment variables listed in config.mjs.
import { spawn } from "node:child_process";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";

const here = dirname(fileURLToPath(import.meta.url));
const suite = ["e2e", "features", "outcome", "criteria", "mutate", "conflict", "actors", "newareas", "pickers", "capabilities", "structure", "planner", "workload"];
const tests = process.argv.length > 2 ? process.argv.slice(2) : suite;
for (const name of tests) if (!suite.includes(name)) throw new Error("Unknown browser test " + name);
const failed = [];

for (const name of tests) {
  const code = await new Promise((resolve) => {
    const child = spawn(process.execPath, [join(here, `${name}.mjs`)], { stdio: ["ignore", "pipe", "pipe"], env: process.env });
    let output = "";
    child.stdout.on("data", (chunk) => (output += chunk));
    child.stderr.on("data", (chunk) => (output += chunk));
    child.on("close", (exit) => {
      const failedCheck = /^\s*FAIL\b/m.test(output);
      const lines = output.split("\n").filter((line) => exit !== 0 || /^(PASS|FAIL|SKIP)|PASS$|Error/.test(line));
      console.log(`== ${name}`);
      for (const line of lines) console.log(`   ${line}`);
      resolve(failedCheck ? 1 : (exit ?? 1));
    });
  });
  if (code !== 0) failed.push(name);
}

console.log(failed.length ? `Failed: ${failed.join(", ")}` : "All browser tests passed.");
process.exitCode = failed.length ? 1 : 0;
