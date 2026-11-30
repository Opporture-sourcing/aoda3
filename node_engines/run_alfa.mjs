// Siteimprove Alfa runner (https://github.com/Siteimprove/alfa), MIT licensed.
// Loads each page in Playwright-controlled Chrome, converts the live DOM into an Alfa Page
// via @siteimprove/alfa-playwright, and evaluates all stable Alfa rules (@siteimprove/alfa-rules).
// Only "failed" (definite) and "cantTell" (needs manual review) outcomes are exported.
import { chromium } from "playwright";
import { Playwright } from "@siteimprove/alfa-playwright";
import { Audit, Outcome } from "@siteimprove/alfa-act";
import { Rules } from "@siteimprove/alfa-rules";
import { readInput, writeOutput, packageVersion, errorMessage, withTimeout, main } from "./lib/common.mjs";


function serializeTarget(target) {
  // Targets are usually Alfa DOM elements; fall back to JSON serialisation for other targets.
  const out = { path: null, html: null };
  try {
    if (typeof target.path === "function") out.path = target.path();
  } catch { /* ignore */ }
  try {
    const json = typeof target.toJSON === "function" ? target.toJSON() : null;
    if (json && json.type === "element") {
      const attrs = (json.attributes || [])
        .map((a) => (a.value === "" ? a.name : `${a.name}="${a.value}"`))
        .join(" ");
      out.html = `<${json.name}${attrs ? " " + attrs : ""}>`;
    } else if (json && json.type === "text") {
      out.html = String(json.data || "").slice(0, 300);
    } else if (json && json.type === "document") {
      out.html = "<html> (document)";
    }
  } catch { /* ignore */ }
  if (!out.html) {
    try { out.html = String(target).slice(0, 500); } catch { /* ignore */ }
  }
  return out;
}

function serializeOutcome(outcome, kind) {
  const rule = outcome.rule;
  const requirements = [];
  for (const req of rule.requirements ?? []) {
    try {
      const json = req.toJSON();
      requirements.push({ type: json.type, chapter: json.chapter ?? null, uri: json.uri ?? req.uri ?? null });
    } catch { /* ignore */ }
  }
  const messages = [];
  try {
    const json = outcome.toJSON();
    const expectations = json.expectations || [];
    for (const [id, result] of expectations) {
      const value = result && (result.error ?? result.value);
      const message = value && (value.message ?? value);
      if (message && typeof message === "string") messages.push({ id, outcome: result.type, message });
    }
  } catch { /* ignore */ }
  const tags = [];
  for (const tag of rule.tags ?? []) {
    try { const j = tag.toJSON(); tags.push(j.scope ?? j.stability ?? j.type ?? JSON.stringify(j)); } catch { /* ignore */ }
  }
  return {
    outcome: kind,
    ruleUri: rule.uri,
    ruleId: rule.uri.split("/").pop(),
    requirements,
    tags,
    target: serializeTarget(outcome.target),
    messages,
  };
}

main(async () => {
  const { input, outputPath } = readInput();
  const result = { engine: "siteimprove_alfa", engineVersion: packageVersion("@siteimprove/alfa-rules"), pages: [] };
  const browser = await chromium.launch({
    executablePath: input.chromePath,
    args: input.chromeArgs,
    headless: true,
  });
  try {
    const rules = [...Rules.values()];
    for (const url of input.urls) {
      const context = await browser.newContext({ ignoreHTTPSErrors: false });
      const page = await context.newPage();
      try {
        const response = await page.goto(url, { waitUntil: "load", timeout: input.timeoutMs });
        if (!response || !response.ok()) throw new Error(`HTTP ${response ? response.status() : "no response"}`);
        await page.waitForTimeout(input.options.settleMs ?? 1000);
        const findings = await withTimeout((async () => {
          const handle = await page.evaluateHandle(() => window.document);
          const alfaPage = await Playwright.toPage(handle);
          const outcomes = await Audit.of(alfaPage, rules).evaluate();
          const out = [];
          for (const outcome of outcomes) {
            if (Outcome.isFailed(outcome)) out.push(serializeOutcome(outcome, "failed"));
            else if (Outcome.isCantTell(outcome)) out.push(serializeOutcome(outcome, "cantTell"));
          }
          return out;
        })(), input.timeoutMs * 3, `Alfa audit of ${url}`);
        result.pages.push({ url, finalUrl: page.url(), status: "ok", findings });
      } catch (err) {
        result.pages.push({ url, status: "error", error: errorMessage(err) });
      } finally {
        await context.close();
      }
    }
  } finally {
    await browser.close();
  }
  writeOutput(outputPath, result);
});
