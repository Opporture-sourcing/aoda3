// Exports Sa11y check-key -> WCAG success criteria using the ACT-rule mapping that ships with the
// Sa11y package (node_modules/sa11y/conformance/mapping/act-rule-mapping.js).
// Usage: node sa11y_wcag_map.mjs <output.json>
import { writeFileSync } from "node:fs";
import { actRuleMapping } from "sa11y/conformance/mapping/act-rule-mapping.js";

const out = {};
for (const [actId, rule] of Object.entries(actRuleMapping)) {
  for (const key of rule.checkKeys || []) {
    out[key] = out[key] || { wcag: [], actRules: [] };
    for (const sc of rule.wcag || []) if (!out[key].wcag.includes(sc)) out[key].wcag.push(sc);
    out[key].actRules.push({ id: actId, name: rule.ruleName, coverage: rule.coverage });
  }
}
writeFileSync(process.argv[2], JSON.stringify(out, null, 2));
