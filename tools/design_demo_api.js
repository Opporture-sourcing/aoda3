/* AODA Shield – DESIGN PREVIEW data layer.
   Loaded only in the client design package (design/). It answers every API call with demo data so the
   complete workflow can be clicked through without a server: nothing is sent or stored anywhere
   (state lives in this browser tab's sessionStorage only). */
(function () {
  "use strict";

  const ENGINES = ["Sentinel", "Bastion", "Polaris", "Pathfinder", "Beacon", "Atlas", "Insight"]
    .map((name, i) => ({ id: `engine_${i + 1}`, name }));
  const SCAN_SECONDS = 14;
  const SUMMARY = { pages_scanned: 12, engines_completed: 7, engines_total: 7, issue_types: 28, wcag_criteria: 19,
                    issues: { total: 295, critical: 35, serious: 59, moderate: 31, minor: 170, needs_review: 215 } };

  const store = {
    get(k) { try { return JSON.parse(sessionStorage.getItem("demo_" + k)); } catch { return null; } },
    set(k, v) { try { sessionStorage.setItem("demo_" + k, JSON.stringify(v)); } catch { /* ignore */ } },
    del(k) { try { sessionStorage.removeItem("demo_" + k); } catch { /* ignore */ } },
  };
  const wait = (ms) => new Promise((r) => setTimeout(r, ms));
  const unauthorized = () => { const e = new Error("Not signed in."); e.status = 401; return e; };
  // Read at load time: the dashboard removes ?auth=… from the address bar before it calls the API.
  const DEMO_LOGIN = /[?&]demo=1/.test(location.search);

  function scanStatus(scan) {
    const elapsed = (Date.now() - scan.started) / 1000;
    const pct = Math.min(100, Math.round((elapsed / SCAN_SECONDS) * 100));
    const base = { scan_id: scan.scan_id, website_url: scan.website_url, progress: pct };
    if (pct >= 100) return { ...base, status: "Completed", current_stage: "Completed", summary: SUMMARY,
                             engines: ENGINES.map((e) => ({ ...e, status: "completed" })) };
    const stage = pct < 12 ? "Crawling website" : pct < 85 ? "Running accessibility engines" : "Consolidating findings";
    const done = pct < 12 ? 0 : Math.floor(((pct - 12) / 73) * ENGINES.length);
    return { ...base, status: "In Progress", current_stage: stage,
             engines: ENGINES.map((e, i) => ({ ...e, status: i < done ? "completed" : i === done && pct >= 12 ? "running" : "pending" })) };
  }

  function files() {
    return [
      { id: "consolidated_pdf", label: "Consolidated report (PDF)", type: "pdf", group: "consolidated", primary: true },
      { id: "consolidated_md", label: "Consolidated report (Markdown)", type: "md", group: "consolidated" },
      ...ENGINES.map((e) => ({ id: e.id, label: `${e.name} report`, type: "md", group: "engine" })),
    ];
  }

  window.AODA_MOCK = async function (path, options = {}) {
    const method = (options.method || "GET").toUpperCase();
    const body = options.body ? JSON.parse(options.body) : {};
    await wait(method === "GET" ? 120 : 700);

    if (path === "/config") return {
      app_name: "AODA Shield", brand_company_name: "Invinci", max_pages_per_site: 25, max_crawl_depth: 3,
      engines: ENGINES,
      recaptcha: { enabled: true, site_key: "demo" },
    };

    if (path === "/scans" && method === "POST") {
      const scan = { scan_id: "demo-" + Date.now(), started: Date.now(), website_url: body.website_url };
      store.set("scan", scan);
      return { scan_id: scan.scan_id, access_token: "demo", status: "Started", reused: false,
               website_url: scan.website_url, message: "Your accessibility scan has started." };
    }

    let m = path.match(/^\/scans\/([^/]+)$/);
    if (m) {
      const scan = store.get("scan");
      if (!scan || scan.scan_id !== decodeURIComponent(m[1])) { const e = new Error("Scan not found"); e.status = 404; throw e; }
      return scanStatus(scan);
    }

    m = path.match(/^\/scans\/([^/]+)\/unlock$/);
    if (m && method === "POST") {
      store.set("pending_user", { user_name: body.user_name, email: body.email });
      return { message: `We've sent a verification link to ${body.email}.`, expires_in_hours: 24,
               demo_link: "dashboard.html?auth=verified&demo=1" };
    }

    if (path === "/auth/login-link" && method === "POST") {
      store.set("pending_user", { user_name: "", email: body.email });
      return { message: "If this email has reports, a sign-in link is on its way.", demo_link: "dashboard.html?auth=verified&demo=1" };
    }

    if (path === "/me") {
      if (DEMO_LOGIN && store.get("pending_user")) store.set("user", store.get("pending_user"));
      const user = store.get("user");
      if (!user) throw unauthorized();
      return user;
    }

    if (path === "/me/reports") {
      if (!store.get("user")) throw unauthorized();
      const scan = store.get("scan");
      const reports = [];
      if (scan) reports.push({ scan_id: scan.scan_id, website_url: scan.website_url,
        completed_at: new Date(scan.started + SCAN_SECONDS * 1000).toISOString(), summary: SUMMARY, files: files() });
      reports.push({ scan_id: "demo-older", website_url: "https://www.example.com/", completed_at: new Date(Date.now() - 6 * 864e5).toISOString(),
        summary: { pages_scanned: 18, issues: { total: 142, critical: 9, serious: 31, moderate: 40, minor: 62, needs_review: 88 } },
        files: files() });
      return { reports };
    }

    if (path === "/auth/logout") { store.del("user"); store.del("pending_user"); return { ok: true }; }

    throw new Error("Not available in the design preview.");
  };
})();
