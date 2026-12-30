---
name: office-docs
description: Inspect, edit, and create spreadsheets, word processing documents, presentations, and calendar/contact files (.xlsx/.ods, .docx/.odt, .pptx, .ics/.vcf).
---

# Office Documents, Spreadsheets & Productivity Files

The helper scripts (`import-sheet.py`, `export-sheet.py`, `doc-to-md.sh`, `md-to-doc.sh`, `ppt-to-md.py`) live in this skill's `scripts/` subdirectory and are NOT on PATH — invoke them by absolute path, e.g. `~/.pi/agent/skills/office-docs/scripts/doc-to-md.sh`.

Do not load raw binary archives (`.ods`, `.xlsx`, `.odt`, `.docx`, `.odp`, `.pptx`) or large CSVs directly into context. Convert or parse them into `/tmp/` working files (`SQLite` or `Markdown`) first so only compact query results enter the context window.

---

## Part 1: Spreadsheets (`.ods`, `.xlsx`, `.xls`, `.csv`)

### A. Import & Export via SQLite (`import-sheet.py` & `export-sheet.py`)
`import-sheet.py` loads single-sheet files, `.csv` files, or every tab of a multi-sheet workbook into separate tables in `/tmp/work.db`:

```bash
# Import all sheets (or a single CSV) into /tmp/work.db
import-sheet.py /path/to/workbook.ods [/tmp/work.db] [optional_single_table_name]

# Handle sheets with title rows above the real header:
import-sheet.py /path/to/workbook.xlsx /tmp/work.db --skip-rows 3      # drop first N rows, then first remaining row = header
import-sheet.py /path/to/workbook.xlsx /tmp/work.db --header-row 4     # row 4 (1-indexed, absolute) is the header
import-sheet.py /path/to/workbook.xlsx /tmp/work.db --range B2:K50     # only that region (A1 notation, inclusive ends)

# --range also accepts open bands: A:C (columns), 2:10 (rows), A1: (open end)

# Export specific tables (or omit table names to export all tables)
export-sheet.py /tmp/work.db /path/to/output.ods [table1 table2 ...]
export-sheet.py /tmp/work.db /path/to/output.xlsx [table1 table2 ...]
export-sheet.py /tmp/work.db /path/to/output.csv single_table
export-sheet.py /tmp/work.db /path/to/output.pdf [table1 table2 ...]
```

### B. Fix Column Data Types in SQLite
`import-sheet.py` stores all columns as `TEXT`, which breaks `SUM()`, `AVG()`, and numeric `ORDER BY`. Because SQLite does not support `ALTER TABLE ... ALTER COLUMN`, inspect the top rows (`sqlite3 -header -column /tmp/work.db "SELECT * FROM raw_import LIMIT 5;"`) and recreate the table with explicit casts:

```sql
CREATE TABLE data AS
SELECT
    id,
    name,
    CAST(quantity AS INTEGER) AS quantity,
    CAST(REPLACE(REPLACE(price, '$', ''), ',', '') AS REAL) AS price
FROM raw_import;
DROP TABLE raw_import;
```

### C. In-Place Formula & Style Preservation (`openpyxl` & `odfpy`)
When updating an existing template where formulas, charts, or cell colors must stay intact, edit the file directly in Python rather than round-tripping through SQLite:
* **`.xlsx`:** Load with `openpyxl.load_workbook("file.xlsx", data_only=False)`, assign `ws["B4"] = 42`, and call `wb.save("file.xlsx")`.
* **`.ods`:** Load with `odf.opendocument.load("file.ods")` and modify `TableCell` elements via `odfpy`.

---

## Part 2: Word Processing Documents (`.odt`, `.docx`, `.doc`, `.rtf`)

### 1. Convert Document to Markdown (`doc-to-md.sh`)
Convert rich documents into CommonMark Markdown (defaults to `/tmp/<basename>.md`) before reading or editing:

```bash
doc-to-md.sh /path/to/document.docx [/tmp/document.md]
```

### 2. Convert Markdown to Document (`md-to-doc.sh`)
Render a Markdown file back into `.odt`, `.docx`, `.rtf`, or `.pdf` (inferred from the output extension):

```bash
md-to-doc.sh /tmp/document.md /path/to/output.odt
md-to-doc.sh /tmp/document.md /path/to/output.docx
md-to-doc.sh /tmp/document.md /path/to/output.pdf
```

### 3. Caveats
* **CommonMark Scope:** LibreOffice Writer targets standard CommonMark. Stick to standard headings (`#`), bold/italic, lists, blockquotes, code blocks, and links; avoid complex GFM extensions (task checkboxes, footnotes).
* **Layout & Media:** Round-tripping through Markdown strips complex multi-column layouts, headers/footers, tracked changes, and embedded images.
* **LibreOffice Markdown Filter Losses:** The `md:Markdown` export emits blockquotes as plain paragraphs (the `>` marker is dropped) and drops code-fence language hints (```python becomes ```). Don't rely on `doc-to-md.sh` output to preserve those constructs.

---

## Part 3: Presentations (`.odp`, `.pptx`)

`doc-to-md.sh` uses LibreOffice Writer's Markdown filter and **will fail** on presentations. Use `ppt-to-md.py` to extract slide text and speaker notes into Markdown (defaults to `/tmp/<basename>.md`):

```bash
ppt-to-md.py /path/to/deck.pptx [/tmp/deck.md]
ppt-to-md.py /path/to/deck.odp [/tmp/deck.md]
```

* **Image-only decks:** scanned/image-only slides extract as empty slide headings (no `<a:t>` runs exist). Verify with `unzip -p deck.pptx 'ppt/slides/slide*.xml' | grep -c '<a:t>'`; if zero, extract `ppt/media/*.png` and OCR, or convert the deck to PDF and use the pdf-utilities skill.
* **Convert presentations to PDF:** Use `soffice --headless -env:UserInstallation="file:///tmp/lo_ppt_$$" --convert-to pdf --outdir /tmp/ deck.odp`.

---

## Part 4: Calendar (`.ics`) & Contact (`.vcf`) Files

`.ics` (iCalendar) and `.vcf` (vCard) files are line-folded plain text (`CRLF` line endings, lines >75 octets wrapped with a leading space). Unfold wrapped lines before parsing with shell tools, or use Python:

* **Quick shell inspection (unfolding continuation lines first):**
  ```bash
  # Unfold wrapped lines and inspect summary/time/attendees in .ics
  sed ':a;N;$!ba;s/\r\n //g;s/\n //g' invite.ics | grep -E '^(SUMMARY|DTSTART|DTEND|LOCATION|ORGANIZER|ATTENDEE):'

  # Unfold wrapped lines and inspect names/emails/phones in .vcf
  sed ':a;N;$!ba;s/\r\n //g;s/\n //g' contacts.vcf | grep -E '^(FN|EMAIL|TEL|ORG):'
  ```

* **Generate a clean `.ics` event via Python:**
  ```python
  from datetime import datetime, timezone
  import uuid

  lines = [
      "BEGIN:VCALENDAR",
      "VERSION:2.0",
      "PRODID:-//Llamora//PiAgent//EN",
      "BEGIN:VEVENT",
      f"UID:{uuid.uuid4()}",
      f"DTSTAMP:{datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')}",
      "DTSTART:20261222T140000Z",
      "DTEND:20261222T150000Z",
      "SUMMARY:Project Sync",
      "END:VEVENT",
      "END:VCALENDAR",
      "",
  ]
  with open("/tmp/event.ics", "wb") as f:
      f.write("\r\n".join(lines).encode("utf-8"))
  ```

---

## Delegating Work

Use the `delegate` tool for office-file work that is bulky, batched, or must not touch the main context:

- **Batch conversion:** one `delegate` call with an ARRAY of tasks — each task runs one `scripts/doc-to-md.sh` or `scripts/ppt-to-md.py` invocation on a different file (pass the absolute path per file), and only the final summaries return.
- **Read-only inspection of unfamiliar files:** delegate with `read_only: true` to run `scripts/import-sheet.py` + `sqlite3` schema queries on `.xlsx`/`.ods`, or `unzip -l`/`unzip -p ... 'ppt/slides/slide*.xml' | grep -c '<a:t>'` checks on `.docx`/`.pptx`, so nothing writes outside `/tmp` and `~/.pi`.
- **Keep dumps out of context:** have the child write full cell dumps/extracted Markdown to `/tmp/<name>.db` or `/tmp/<name>.md` and return only findings (sheet names, row counts, column types, anomalies) — never paste the raw extraction into the main session.
- **Multi-file .ics/.vcf triage:** batch one task per file with the unfold-and-`grep` commands above; the child reports matching SUMMARY/DTSTART/attendee lines instead of loading raw folded files.
- **Long soffice conversions:** delegate `soffice --headless --convert-to pdf` runs (unique `-env:UserInstallation=file:///tmp/lo_ppt_$$`) so slow conversions don't block or bloat the parent session.
