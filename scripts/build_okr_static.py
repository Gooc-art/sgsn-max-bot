"""Build the single Object Storage page using the checked-out web sources."""
import argparse
import re
from pathlib import Path

parser = argparse.ArgumentParser()
parser.add_argument("endpoint", help="Exact Cloud Functions invocation URL")
parser.add_argument("--source", type=Path, default=Path(__file__).resolve().parents[1] / "okr_app")
parser.add_argument("--output", type=Path, default=Path("okr.html"))
args = parser.parse_args()
if not re.fullmatch(r"https://functions\.yandexcloud\.net/[a-z0-9]{20}", args.endpoint):
    parser.error("Use an HTTPS functions.yandexcloud.net invocation URL with a function ID")
html = (args.source / "index.html").read_text(encoding="utf-8")
script = (args.source / "dashboard.js").read_text(encoding="utf-8")
tag = '<script defer src="./dashboard.js"></script>'
if html.count(tag) != 1 or "</script" in script.lower() or html.count("</head>") != 1:
    raise SystemExit("Unexpected dashboard source layout")
csp = ("default-src 'none'; script-src 'unsafe-inline' https://st.max.ru; "
       "style-src 'unsafe-inline'; connect-src https://storage.yandexcloud.net " +
       args.endpoint + "; img-src data:; base-uri 'none'")
meta = ('  <meta name="okr-object-storage">\n'
        f'  <meta name="okr-dashboard-function" content="{args.endpoint}">\n'
        f'  <meta http-equiv="Content-Security-Policy" content="{csp}">\n')
html = html.replace("</head>", meta + "</head>").replace(tag, "<script>\n" + script + "\n  </script>")
args.output.write_text(html, encoding="utf-8")
