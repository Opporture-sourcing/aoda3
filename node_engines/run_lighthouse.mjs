// Google Lighthouse runner (https://github.com/GoogleChrome/lighthouse), Apache-2.0 licensed.
// Runs only the "accessibility" category. Lighthouse's accessibility audits are powered by axe-core,
// so its findings overlap with the axe-core engine; the category score is Lighthouse's own
// weighted metric (https://developer.chrome.com/docs/lighthouse/accessibility/scoring).
import lighthouse from "lighthouse";
import * as chromeLauncher from "chrome-launcher";
import { readInput, writeOutput, packageVersion, errorMessage, main } from "./lib/common.mjs";

function extractAudit(audit, ref) {
  const items = (audit.details && audit.details.items) || [];
  const debug = (audit.details && audit.details.debugData) || {};
  return {
    id: audit.id,
    title: audit.title,
    description: audit.description,
    score: audit.score,
    scoreDisplayMode: audit.scoreDisplayMode,
    weight: ref ? ref.weight : null,
    group: ref ? ref.group : null,
    impact: debug.impact || null,
    tags: debug.tags || [],
    nodes: items
      .map((it) => it.node)
      .filter(Boolean)
      .map((n) => ({
        selector: n.selector || null,
        snippet: n.snippet || null,
        nodeLabel: n.nodeLabel || null,
        explanation: n.explanation || null,
        path: n.path || null,
      })),
  };
}

main(async () => {
  const { input, outputPath } = readInput();
  const result = { engine: "lighthouse", engineVersion: packageVersion("lighthouse"), pages: [] };
  const chrome = await chromeLauncher.launch({
    chromePath: input.chromePath,
    chromeFlags: ["--headless=new", ...input.chromeArgs],
  });
  try {
    for (const url of input.urls) {
      try {
        const runnerResult = await lighthouse(
          url,
          { port: chrome.port, output: "json", logLevel: "error", onlyCategories: ["accessibility"],
            maxWaitForLoad: input.timeoutMs },
        );
        const lhr = runnerResult.lhr;
        if (lhr.runtimeError) throw new Error(`${lhr.runtimeError.code}: ${lhr.runtimeError.message}`);
        const category = lhr.categories.accessibility;
        const refs = new Map(category.auditRefs.map((r) => [r.id, r]));
        const failed = [];
        const manual = [];
        for (const ref of category.auditRefs) {
          const audit = lhr.audits[ref.id];
          if (!audit) continue;
          if (audit.scoreDisplayMode === "manual") manual.push(extractAudit(audit, refs.get(ref.id)));
          else if (audit.scoreDisplayMode === "binary" && audit.score !== null && audit.score < 1) {
            failed.push(extractAudit(audit, refs.get(ref.id)));
          }
        }
        result.pages.push({
          url,
          finalUrl: lhr.finalDisplayedUrl,
          status: "ok",
          score: category.score,
          lighthouseVersion: lhr.lighthouseVersion,
          failedAudits: failed,
          manualAudits: manual,
          runWarnings: lhr.runWarnings || [],
        });
      } catch (err) {
        result.pages.push({ url, status: "error", error: errorMessage(err) });
      }
    }
  } finally {
    await chrome.kill();
  }
  writeOutput(outputPath, result);
});
