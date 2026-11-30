// Shared helpers for AODA Shield Node.js engine runners.
//
// Contract for every runner:
//   node run_<engine>.mjs <input.json> <output.json>
// input.json : { urls: string[], chromePath: string, chromeArgs: string[], timeoutMs: number, options: {} }
// output.json: { engine, engineVersion, pages: [{ url, status: "ok"|"error", error?, ... }] }
//
// Runners never fabricate results: a page that cannot be scanned is reported with status "error".
import { readFileSync, writeFileSync } from "node:fs";
import { createRequire } from "node:module";

const require = createRequire(import.meta.url);

export function readInput() {
  const [inputPath, outputPath] = process.argv.slice(2);
  if (!inputPath || !outputPath) {
    console.error("usage: node run_<engine>.mjs <input.json> <output.json>");
    process.exit(2);
  }
  const input = JSON.parse(readFileSync(inputPath, "utf8"));
  input.urls = Array.isArray(input.urls) ? input.urls : [];
  input.chromeArgs = Array.isArray(input.chromeArgs) ? input.chromeArgs : [];
  input.timeoutMs = Number(input.timeoutMs) || 60000;
  input.options = input.options || {};
  return { input, outputPath };
}

export function writeOutput(outputPath, payload) {
  writeFileSync(outputPath, JSON.stringify(payload, null, 2), "utf8");
}

export function packageVersion(name) {
  try {
    return require(`${name}/package.json`).version;
  } catch {
    return "unknown";
  }
}

export function errorMessage(err) {
  if (!err) return "Unknown error";
  return String(err.message || err).slice(0, 2000);
}

export async function withTimeout(promise, ms, label) {
  let timer;
  const timeout = new Promise((_, reject) => {
    timer = setTimeout(() => reject(new Error(`${label} timed out after ${ms} ms`)), ms);
  });
  try {
    return await Promise.race([promise, timeout]);
  } finally {
    clearTimeout(timer);
  }
}

export async function main(fn) {
  try {
    await fn();
    process.exit(0);
  } catch (err) {
    console.error(err && err.stack ? err.stack : String(err));
    process.exit(1);
  }
}
