"""Add the execution dashboard to a verified copy of the active OKR HTML."""
from __future__ import annotations

import argparse
from hashlib import sha256
from pathlib import Path
import re

ASSETS = Path(__file__).resolve().parents[1] / "assignment_mini"


def build(page, expected_hash):
    if sha256(page).hexdigest() != expected_hash:
        raise ValueError("Unexpected OKR source revision; review the live source before composing")
    css, html, js = ((ASSETS / f"section.{ext}").read_text(encoding="utf-8") for ext in ("css", "html", "js"))
    if (re.search(r"</style", css, re.I) or re.search(r"</script", js, re.I)
            or re.search(r"</?(?:body|head|script|meta|style)\b", html, re.I)):
        raise ValueError("Unexpected markup in isolated execution assets")
    if (page.count(b"</head>") != 1 or page.count(b"</body>") != 1
            or b'name="okr-dashboard-function"' not in page or b'id="execution-main"' in page):
        raise ValueError("Expected unmodified production OKR shell")
    return page.replace(b"</head>", ("\n<style id=\"execution-css\">\n" + css + "\n</style>\n").encode() + b"</head>").replace(
        b"</body>", ("\n" + html + "\n<script id=\"execution-js\">\n" + js + "\n</script>\n").encode() + b"</body>")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base", required=True, type=Path)
    parser.add_argument("--sha256", required=True)
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    if args.base.resolve() == args.output.resolve():
        parser.error("output must not replace the source")
    args.output.write_bytes(build(args.base.read_bytes(), args.sha256))


if __name__ == "__main__":
    main()
