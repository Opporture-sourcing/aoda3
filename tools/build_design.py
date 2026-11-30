#!/usr/bin/env python3
"""Build the client design package (design/) from the live frontend (frontend/).

The design package uses exactly the same HTML, CSS and JS as the application, plus
tools/design_demo_api.js, which replaces every API call with demo data. Nothing is sent to a server.

Usage:  python3 tools/build_design.py
Keeps design/previous-options/ (earlier design options), README.txt and any .zip files untouched.
"""
from __future__ import annotations

import re
import shutil
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SRC = ROOT / "frontend"
DST = ROOT / "design"
PAGES = ["index.html"]  # dashboard.html is paused while the scan page uses the single form
FILES = ["css/app.css", "js/common.js", "js/scan.js",
         "assets/favicon.png", "assets/invinci-logo.png"]
KEEP = {"previous-options", "README.txt"}


def main() -> None:
    DST.mkdir(exist_ok=True)
    for child in DST.iterdir():                       # clean everything except kept items
        if child.name in KEEP or child.suffix == ".zip":   # never delete archives the team created
            continue
        shutil.rmtree(child) if child.is_dir() else child.unlink()

    for rel in FILES:
        (DST / rel).parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(SRC / rel, DST / rel)
    shutil.copy2(ROOT / "tools" / "design_demo_api.js", DST / "js" / "demo-api.js")

    for page in PAGES:
        html = (SRC / page).read_text(encoding="utf-8")
        html = re.sub(r"\s*<!-- Optional: absolute API base URL.*?-->", "", html)
        html = re.sub(r'\s*<meta name="aoda-api-base" content="">', "", html)
        html = html.replace('<script src="js/common.js"></script>',
                            '<script src="js/demo-api.js"></script>\n  <script src="js/common.js"></script>')
        assert "demo-api.js" in html, page
        (DST / page).write_text(html, encoding="utf-8")

    leaks = [p for p in DST.rglob("*") if p.is_file() and p.suffix in {".html", ".js"}
             and "previous-options" not in p.parts and re.search(r"127\.0\.0\.1|uvicorn", p.read_text(errors="ignore"))]
    print(f"Design package built in {DST}")
    if leaks:
        print("NOTE: server references found (harmless in preview, demo mode never uses them):",
              ", ".join(str(p.relative_to(DST)) for p in leaks))


if __name__ == "__main__":
    main()
