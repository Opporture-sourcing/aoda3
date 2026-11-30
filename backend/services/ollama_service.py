"""Ollama integration (local open-source LLM) for AI-assisted consolidation.

What the model is allowed to do:
  * write plain-language titles, descriptions and remediation steps for issue types that were
    detected by the engines,
  * propose which issue types describe the same underlying problem (normalisation),
  * write the executive summary, priority recommendations and conclusion.

Guardrails (enforced in code, not just in the prompt):
  * The model only ever sees real engine findings; it is never asked to find issues.
  * Proposed merges are validated by ``consolidation.merge_issue_types`` (ids must exist, WCAG
    criteria must overlap, automated/manual status must match) and can never drop instances.
  * Text for unknown ids is ignored.
  * Summary text that contains numbers not present in the input statistics, or compliance/
    conformance/score claims, is rejected (the scan then uses a deterministic summary).
  * All model output is escaped before it is placed in Markdown/PDF.
"""
from __future__ import annotations

import json
import logging
import re
import time
from typing import Any, Callable, Optional

import httpx

from backend.config import settings
from backend.services.consolidation import Consolidation, IssueType
from backend.services import wcag_reference as wcag

logger = logging.getLogger(__name__)


class OllamaUnavailableError(RuntimeError):
    pass


class OllamaResponseError(RuntimeError):
    pass


SYSTEM_PROMPT = (
    "You are an accessibility auditor assistant. You receive accessibility findings that were produced by "
    "automated scanning engines (axe-core, IBM Equal Access, Siteimprove Alfa, Pa11y, Sa11y, Lighthouse, "
    "Accessibility Insights). Strict rules: (1) Only describe the findings you are given; never invent new "
    "issues, elements, pages, numbers or engines. (2) Never claim the website is compliant, conformant or "
    "certified, and never produce scores or percentages. (3) Items marked needs_review are NOT confirmed "
    "failures; describe them as requiring manual verification. (4) Be concise, factual and practical. "
    "(5) Respond with JSON only, matching the requested schema."
)

ISSUES_SCHEMA = {
    "type": "object",
    "properties": {
        "issues": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "id": {"type": "string"},
                    "title": {"type": "string"},
                    "description": {"type": "string"},
                    "remediation": {"type": "array", "items": {"type": "string"}},
                    "same_as": {"type": "array", "items": {"type": "string"}},
                },
                "required": ["id", "title", "description", "remediation", "same_as"],
            },
        }
    },
    "required": ["issues"],
}

SUMMARY_SCHEMA = {
    "type": "object",
    "properties": {
        "executive_summary": {"type": "string"},
        "priority_recommendations": {"type": "array", "items": {"type": "string"}},
        "conclusion": {"type": "string"},
    },
    "required": ["executive_summary", "priority_recommendations", "conclusion"],
}

FORBIDDEN_CLAIMS = re.compile(
    r"\b(is|are|being|fully|now|totally)\s+(compliant|conformant|accessible to all|certified)\b|"
    r"\bcompl(y|ies|iant) with (the )?(aoda|wcag|ada|section 508)\b|\b\d+(\.\d+)?\s*%|\bscore[sd]?\b",
    re.I,
)


class OllamaClient:
    def __init__(self, base_url: Optional[str] = None, model: Optional[str] = None,
                 timeout: Optional[int] = None, transport: Optional[httpx.AsyncBaseTransport] = None) -> None:
        self.base_url = (base_url or settings.ollama_base_url).rstrip("/")
        self.model = model or settings.ollama_model
        self.timeout = timeout or settings.ollama_timeout_seconds
        self._transport = transport

    def _client(self, timeout: float) -> httpx.AsyncClient:
        return httpx.AsyncClient(base_url=self.base_url, timeout=timeout, transport=self._transport)

    async def health(self) -> dict:
        """Check that Ollama is reachable and the configured model is pulled."""
        try:
            async with self._client(10) as client:
                resp = await client.get("/api/tags")
                resp.raise_for_status()
                models = [m.get("name", "") for m in resp.json().get("models", [])]
        except (httpx.HTTPError, ValueError) as exc:
            raise OllamaUnavailableError(
                f"Ollama is not reachable at {self.base_url} ({exc.__class__.__name__}: {exc}). "
                "Start Ollama ('ollama serve') or set OLLAMA_BASE_URL.") from exc
        wanted = self.model if ":" in self.model else f"{self.model}:latest"
        if self.model not in models and wanted not in models:
            raise OllamaUnavailableError(
                f"Ollama model '{self.model}' is not available (installed: {', '.join(models) or 'none'}). "
                f"Run 'ollama pull {self.model}' or set OLLAMA_MODEL.")
        return {"reachable": True, "model": self.model, "models": models}

    async def chat_json(self, prompt: str, schema: dict) -> dict:
        body: dict[str, Any] = {
            "model": self.model,
            "messages": [{"role": "system", "content": SYSTEM_PROMPT}, {"role": "user", "content": prompt}],
            "stream": False,
            "format": schema,
            "options": {"temperature": settings.ollama_temperature},
        }
        if settings.ollama_num_ctx > 0:
            body["options"]["num_ctx"] = settings.ollama_num_ctx
        started = time.monotonic()
        try:
            async with self._client(self.timeout) as client:
                resp = await client.post("/api/chat", json=body)
                if resp.status_code == 400:  # older Ollama without structured-output schemas
                    body["format"] = "json"
                    resp = await client.post("/api/chat", json=body)
                resp.raise_for_status()
                data = resp.json()
                content = data.get("message", {}).get("content", "")
        except httpx.TimeoutException as exc:
            raise OllamaUnavailableError(
                f"Ollama did not answer within {self.timeout} s ({exc.__class__.__name__}). "
                "Increase OLLAMA_TIMEOUT_SECONDS or lower OLLAMA_BATCH_SIZE.") from exc
        except httpx.HTTPError as exc:
            raise OllamaUnavailableError(f"Ollama request failed: {exc.__class__.__name__}: {exc}") from exc
        prompt_tokens = data.get("prompt_eval_count")
        logger.info("Ollama answered in %.0f s (model %s, prompt %s tokens, output %s tokens)",
                    time.monotonic() - started, self.model, prompt_tokens, data.get("eval_count"))
        if prompt_tokens and settings.ollama_num_ctx and prompt_tokens >= settings.ollama_num_ctx:
            logger.warning("Ollama prompt (%s tokens) reached the context window (%s); it was probably truncated. "
                           "Lower OLLAMA_BATCH_SIZE or raise OLLAMA_NUM_CTX.", prompt_tokens, settings.ollama_num_ctx)
        try:
            return json.loads(content)
        except json.JSONDecodeError as exc:
            match = re.search(r"\{.*\}", content, re.S)
            if match:
                try:
                    return json.loads(match.group(0))
                except json.JSONDecodeError:
                    pass
            raise OllamaResponseError("Model did not return valid JSON") from exc


# ----------------------------------------------------------------------------------------------
def _issue_payload(t: IssueType) -> dict:
    evidence = []
    for inst in t.instances[:6]:
        for f in inst.findings[:2]:
            if f.evidence and f.evidence not in evidence:
                evidence.append(f.evidence[:300])
    return {
        "id": t.id,
        "wcag": [wcag.describe(c) for c in t.wcag],
        "severity": t.severity,
        "needs_review": t.needs_review,
        "instances": len(t.instances),
        "pages": len(t.pages),
        "engines": t.engines,
        "engine_rules": [f"{e}:{r} – {title[:120]}" for e, r, title in t.rules[:8]],
        "sample_evidence": evidence[:4],
    }


def _clean(text: Any, max_len: int) -> str:
    text = re.sub(r"\s+", " ", str(text or "")).strip()
    return text[:max_len]


def allowed_numbers(stats: dict) -> set[str]:
    nums: set[str] = set()

    def walk(v: Any) -> None:
        if isinstance(v, bool):
            return
        if isinstance(v, (int, float)):
            nums.add(str(int(v)) if float(v).is_integer() else str(v))
        elif isinstance(v, str):
            nums.update(re.findall(r"\d+(?:\.\d+)*", v))
        elif isinstance(v, dict):
            for x in v.values():
                walk(x)
        elif isinstance(v, (list, tuple)):
            for x in v:
                walk(x)

    walk(stats)
    nums.update({"2.0", "2.1", "2.2", "2", "1", "0", "508", "301", "549"})
    return nums


def validate_summary_text(text: str, stats: dict) -> Optional[str]:
    """Return a reason string if the text violates guardrails, else None."""
    if FORBIDDEN_CLAIMS.search(text):
        return "contains a compliance, percentage or score claim"
    allowed = allowed_numbers(stats)
    for num in re.findall(r"(?<![\w.])\d+(?:\.\d+)*(?![\w])", text):
        if num not in allowed:
            return f"mentions the number {num}, which is not in the scan statistics"
    return None


class AIConsolidator:
    def __init__(self, client: Optional[OllamaClient] = None,
                 progress: Optional[Callable[[str], None]] = None) -> None:
        self.client = client or OllamaClient()
        self.notes: list[str] = []
        self.progress = progress  # receives a short status line, e.g. "AI consolidation (Ollama): batch 2/6"

    def _report(self, message: str) -> None:
        logger.info(message)
        if self.progress:
            try:
                self.progress(message)
            except Exception:  # pragma: no cover
                logger.debug("AI progress callback failed", exc_info=True)

    async def enrich_issue_types(self, consolidation: Consolidation) -> list[list[str]]:
        """Ask the model for plain-language text per issue type plus duplicate proposals."""
        types = consolidation.issue_types
        merge_groups: list[list[str]] = []
        size = max(1, settings.ollama_batch_size)
        # Batches ordered by primary WCAG criterion so likely duplicates share a batch.
        ordered = sorted(types, key=lambda t: (wcag.sc_key(t.wcag[0]) if t.wcag else (99,), t.id))
        by_id = {t.id: t for t in types}
        total = (len(ordered) + size - 1) // size
        for start in range(0, len(ordered), size):
            batch = ordered[start:start + size]
            self._report(f"AI consolidation (Ollama): batch {start // size + 1}/{total} "
                         f"({len(batch)} of {len(ordered)} issue types)")
            prompt = (
                "For each accessibility issue below write: a short plain-language title; a 2-3 sentence "
                "description of the problem and who it affects; 2-4 concrete remediation steps for developers or "
                "content editors. Base everything strictly on the given rules and evidence. In 'same_as' list the "
                "ids of OTHER issues in this batch that describe exactly the same underlying problem (otherwise an "
                "empty list). Return {\"issues\": [...]} with one entry per id.\n\nISSUES:\n"
                + json.dumps([_issue_payload(t) for t in batch], ensure_ascii=False, indent=1)
            )
            try:
                data = await self.client.chat_json(prompt, ISSUES_SCHEMA)
            except OllamaResponseError as exc:
                logger.warning("AI enrichment skipped for batch %d/%d: %s", start // size + 1, total, exc)
                self.notes.append(f"AI enrichment skipped for one batch: {exc}")
                continue
            batch_ids = {t.id for t in batch}
            for item in data.get("issues", []) if isinstance(data, dict) else []:
                tid = str(item.get("id", ""))
                if tid not in batch_ids:
                    continue  # ignore anything that is not a real issue id
                t = by_id[tid]
                t.ai_title = _clean(item.get("title"), 160) or None
                t.ai_description = _clean(item.get("description"), 1200) or None
                t.ai_remediation = [_clean(s, 400) for s in (item.get("remediation") or [])
                                    if _clean(s, 400)][:6]
                same = [str(s) for s in (item.get("same_as") or []) if str(s) in batch_ids and str(s) != tid]
                if same:
                    merge_groups.append([tid, *same])
        return merge_groups

    async def summarize(self, stats: dict) -> Optional[dict]:
        prompt = (
            "Write an executive summary (one paragraph, max 150 words), 3-6 priority recommendations, and a short "
            "conclusion (max 80 words) for this automated accessibility audit. Use ONLY the statistics and issue "
            "titles provided; do not introduce any other numbers; do not claim compliance or give scores. Mention "
            "that automated testing cannot detect all accessibility barriers and manual review is required.\n\n"
            "AUDIT DATA:\n" + json.dumps(stats, ensure_ascii=False, indent=1)
        )
        for attempt in range(2):
            self._report(f"AI consolidation (Ollama): executive summary (attempt {attempt + 1})")
            try:
                data = await self.client.chat_json(prompt, SUMMARY_SCHEMA)
            except OllamaResponseError as exc:
                logger.warning("AI summary attempt %d invalid: %s", attempt + 1, exc)
                self.notes.append(f"AI summary attempt {attempt + 1} invalid: {exc}")
                continue
            summary = _clean(data.get("executive_summary"), 1500)
            conclusion = _clean(data.get("conclusion"), 800)
            recs = [_clean(r, 400) for r in (data.get("priority_recommendations") or []) if _clean(r, 400)][:6]
            problems = [p for p in (validate_summary_text(x, stats) for x in [summary, conclusion, *recs]) if p]
            if summary and not problems:
                return {"executive_summary": summary, "conclusion": conclusion, "priority_recommendations": recs}
            reason = problems[0] if problems else "empty summary"
            logger.warning("AI summary attempt %d rejected by guardrails: %s", attempt + 1, reason)
            self.notes.append(f"AI summary attempt {attempt + 1} rejected by guardrails: {reason}")
            prompt += ("\n\nYour previous answer was rejected because it " + reason +
                       ". Use only numbers that appear in AUDIT DATA.")
        return None
