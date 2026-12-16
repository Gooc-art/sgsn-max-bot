from __future__ import annotations

import subprocess
from pathlib import Path
from xml.sax.saxutils import escape, quoteattr


def write_inspector_pdf(
    path: Path, rows: list[list[str]], caption: str, widths: list[int], *, hyperlink_column: int | None = None,
) -> None:
    source = path.with_suffix(".fodt")
    total_width = sum(widths)
    column_styles = "".join(
        f'<style:style style:name="Col{index}" style:family="table-column">'
        f'<style:table-column-properties style:column-width="{27.3 * width / total_width:.3f}cm"/>'
        "</style:style>"
        for index, width in enumerate(widths, 1)
    )
    columns = "".join(f'<table:table-column table:style-name="Col{index}"/>' for index in range(1, len(widths) + 1))

    def table_row(row: list[str], header: bool = False) -> str:
        cells = []
        for index, value in enumerate(row, 1):
            if not header and index == hyperlink_column and value.startswith("https://"):
                content = f'<text:a xlink:type="simple" xlink:href={quoteattr(value)}>Открыть программу</text:a>'
            else:
                content = escape(value)
            style = "Header" if header else "Cell"
            cells.append(f'<table:table-cell table:style-name="{style}"><text:p text:style-name="{style}Text">{content}</text:p></table:table-cell>')
        return f'<table:table-row table:style-name="Row">{"".join(cells)}</table:table-row>'

    title, *details = caption.splitlines()
    summary = "".join(f'<text:p text:style-name="Summary">{escape(line)}</text:p>' for line in details)
    source.write_text(f'''<?xml version="1.0" encoding="UTF-8"?>
<office:document
  xmlns:office="urn:oasis:names:tc:opendocument:xmlns:office:1.0"
  xmlns:style="urn:oasis:names:tc:opendocument:xmlns:style:1.0"
  xmlns:text="urn:oasis:names:tc:opendocument:xmlns:text:1.0"
  xmlns:table="urn:oasis:names:tc:opendocument:xmlns:table:1.0"
  xmlns:fo="urn:oasis:names:tc:opendocument:xmlns:xsl-fo-compatible:1.0"
  xmlns:xlink="http://www.w3.org/1999/xlink"
  office:version="1.2" office:mimetype="application/vnd.oasis.opendocument.text">
 <office:styles>
  <style:default-style style:family="paragraph">
   <style:text-properties fo:font-family="Liberation Sans" fo:font-size="9pt" fo:color="#18283a"/>
  </style:default-style>
 </office:styles>
 <office:automatic-styles>
  <style:page-layout style:name="Landscape">
   <style:page-layout-properties fo:page-width="29.7cm" fo:page-height="21cm"
      style:print-orientation="landscape" fo:margin="1.2cm"/>
  </style:page-layout>
  <style:style style:name="Title" style:family="paragraph" style:master-page-name="Report">
   <style:paragraph-properties fo:margin-bottom="0.28cm" fo:keep-with-next="always"/>
   <style:text-properties fo:font-size="17pt" fo:font-weight="bold"/>
  </style:style>
  <style:style style:name="Summary" style:family="paragraph">
   <style:paragraph-properties fo:margin-bottom="0.15cm" fo:keep-with-next="always"/>
  </style:style>
  <style:style style:name="Grid" style:family="table">
   <style:table-properties style:width="27.3cm" table:align="left"/>
  </style:style>
  <style:style style:name="Row" style:family="table-row">
   <style:table-row-properties fo:keep-together="always"/>
  </style:style>
  <style:style style:name="Cell" style:family="table-cell">
   <style:table-cell-properties fo:border="0.5pt solid #c8d2dc" fo:padding="0.12cm" style:vertical-align="top"/>
  </style:style>
  <style:style style:name="Header" style:family="table-cell">
   <style:table-cell-properties fo:border="0.5pt solid #c8d2dc" fo:padding="0.12cm" fo:background-color="#e6edf5"/>
  </style:style>
  <style:style style:name="CellText" style:family="paragraph"/>
  <style:style style:name="HeaderText" style:family="paragraph">
   <style:text-properties fo:font-weight="bold"/>
  </style:style>
  {column_styles}
 </office:automatic-styles>
 <office:master-styles><style:master-page style:name="Report" style:page-layout-name="Landscape"/></office:master-styles>
 <office:body><office:text>
  <text:p text:style-name="Title">{escape(title)}</text:p>
  {summary}
  <table:table table:name="Реестр" table:style-name="Grid">
   {columns}
   <table:table-header-rows>{table_row(rows[0], header=True)}</table:table-header-rows>
   {"".join(table_row(row) for row in rows[1:])}
  </table:table>
 </office:text></office:body>
</office:document>
''', encoding="utf-8")
    subprocess.run(
        ["libreoffice", f"-env:UserInstallation={(path.parent / 'office-profile').resolve().as_uri()}",
         "--headless", "--convert-to", "pdf:writer_pdf_Export", "--outdir", str(path.parent), str(source)],
        check=True, capture_output=True, timeout=60,
    )
    if not path.is_file() or not path.stat().st_size:
        raise RuntimeError("Inspector PDF conversion did not create a file")
