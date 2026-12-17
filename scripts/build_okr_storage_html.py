"""Build the single HTML file uploaded to the OKR Object Storage website."""

from pathlib import Path
import sys


APP = Path(__file__).resolve().parents[1] / "okr_app"


def main() -> None:
    if len(sys.argv) != 2:
        raise SystemExit("Usage: python3 scripts/build_okr_storage_html.py okr.html")
    page = (APP / "index.html").read_text(encoding="utf-8")
    script = (APP / "dashboard.js").read_text(encoding="utf-8")
    page = page.replace(
        '<meta name="referrer" content="no-referrer">',
        '<meta name="referrer" content="no-referrer">\n'
        '  <meta name="okr-object-storage">\n'
        '  <meta http-equiv="Content-Security-Policy" content="default-src \'none\'; '
        'script-src \'unsafe-inline\' https://st.max.ru; style-src \'unsafe-inline\'; '
        'connect-src https://storage.yandexcloud.net; img-src data:; base-uri \'none\'">',
    )
    marker = '<script defer src="./dashboard.js"></script>'
    if marker not in page or "</script" in script.casefold():
        raise ValueError("The dashboard script cannot be embedded")
    Path(sys.argv[1]).write_text(page.replace(marker, f"<script defer>\n{script}\n</script>"), encoding="utf-8")


if __name__ == "__main__":
    main()
