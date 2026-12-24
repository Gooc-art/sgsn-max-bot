"""Build the isolated Open UI candidate; never deploys."""
import argparse
from pathlib import Path
import re
BASE = Path(__file__).resolve().parent
def build(output, endpoint):
    if not re.fullmatch(r"https://functions\.yandexcloud\.net/[a-z0-9]+", endpoint):
        raise ValueError("Expected the existing Yandex Cloud Functions HTTPS URL")
    source=(BASE/"index.html").read_text()
    config=(
        '<meta name="okr-object-storage">\n'
        f'<meta name="okr-dashboard-function" content="{endpoint}">\n'
        '<meta http-equiv="Content-Security-Policy" content="default-src \'none\'; '
        "script-src 'unsafe-inline' https://st.max.ru; style-src 'unsafe-inline'; "
        f"connect-src https://storage.yandexcloud.net {endpoint}; img-src data:; font-src data:; base-uri 'none'\">"
    )
    css=(BASE/"style.css").read_text()
    scripts=[(BASE/name).read_text() for name in ("okr.js","execution.js","interactions.js")]
    assert "</style" not in css.casefold() and all("</script" not in js.casefold() for js in scripts)
    result=source.replace("<!-- OPENUI_CONFIG -->",config).replace("<!-- OPENUI_CSS -->",f"<style>\n{css}\n</style>").replace("<!-- OPENUI_SCRIPTS -->","\n".join(f"<script>\n{js}\n</script>" for js in scripts))
    Path(output).write_text(result,encoding="utf-8")
if __name__=="__main__":
    p=argparse.ArgumentParser()
    p.add_argument("output")
    p.add_argument("--endpoint",required=True)
    a=p.parse_args()
    build(a.output,a.endpoint)
