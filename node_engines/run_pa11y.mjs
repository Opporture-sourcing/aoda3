// Pa11y runner (https://github.com/pa11y/pa11y), LGPL-3.0 licensed.
// Uses Pa11y's default HTML_CodeSniffer ("htmlcs") runner, which is a rule engine independent of
// axe-core, so it adds genuinely different coverage to the AODA Shield engine set.
// One Puppeteer browser is reused across pages via Pa11y's `browser` option.
import { createRequire } from "node:module";
import { readInput, writeOutput, packageVersion, errorMessage, main } from "./lib/common.mjs";

const require = createRequire(import.meta.url);
const pa11y = require("pa11y");
const puppeteer = require("puppeteer");

main(async () => {
  const { input, outputPath } = readInput();
  const opts = input.options;
  const result = {
    engine: "pa11y",
    engineVersion: packageVersion("pa11y"),
    runner: "htmlcs",
    standard: opts.standard || "WCAG2AA",
    pages: [],
  };
  const browser = await puppeteer.launch({
    executablePath: input.chromePath,
    args: input.chromeArgs,
    headless: true,
  });
  try {
    for (const url of input.urls) {
      const page = await browser.newPage();
      try {
        const res = await pa11y(url, {
          browser,
          page,
          standard: result.standard,
          runners: ["htmlcs"],
          includeWarnings: opts.includeWarnings !== false,
          includeNotices: opts.includeNotices === true,
          timeout: input.timeoutMs,
          wait: opts.waitMs ?? 500,
          log: { debug: () => {}, error: () => {}, info: () => {} },
        });
        result.pages.push({
          url,
          finalUrl: res.pageUrl,
          documentTitle: res.documentTitle,
          status: "ok",
          issues: res.issues.map((i) => ({
            code: i.code,
            type: i.type,
            typeCode: i.typeCode,
            message: i.message,
            context: i.context,
            selector: i.selector,
            runner: i.runner,
          })),
        });
      } catch (err) {
        result.pages.push({ url, status: "error", error: errorMessage(err) });
      } finally {
        await page.close().catch(() => {});
      }
    }
  } finally {
    await browser.close();
  }
  writeOutput(outputPath, result);
});
