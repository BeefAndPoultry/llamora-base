#!/usr/bin/python3
"""Import spreadsheet files (.xlsx, .ods, .xls, .csv) into SQLite tables.

By default the first non-empty row of each sheet becomes the header row.
Use --skip-rows / --header-row when title rows sit above the header, or
--range to import only part of the grid.
"""
import argparse
import csv
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import tempfile


def sanitize_table_name(name, index):
    clean = re.sub(r"[^a-zA-Z0-9_]", "_", name.strip()).strip("_")
    if not clean or clean[0].isdigit():
        clean = f"sheet_{index}_{clean}" if clean else f"sheet_{index}"
    return clean.lower()


def unique_headers(raw_headers):
    seen = {}
    headers = []
    for idx, h in enumerate(raw_headers, 1):
        col = str(h).strip() if h is not None and str(h).strip() else f"col_{idx}"
        if col in seen:
            seen[col] += 1
            col = f"{col}_{seen[col]}"
        else:
            seen[col] = 0
        headers.append(col)
    return headers


def _is_empty_row(row):
    return not any(cell is not None and str(cell).strip() != "" for cell in row)


def col_letters_to_index(letters):
    """'A' -> 0, 'K' -> 10, 'AA' -> 26. Empty -> None."""
    if not letters:
        return None
    idx = 0
    for ch in letters.upper():
        idx = idx * 26 + (ord(ch) - ord("A") + 1)
    return idx - 1


def parse_range_part(part):
    """Parse one side of an A1 range ('A1', 'K', '50', ''). Returns
    (col, row), 0-indexed, None where absent."""
    m = re.fullmatch(r"([A-Za-z]*)(\d*)", part.strip())
    if not m:
        raise ValueError(f"Invalid range part: {part!r}")
    letters, digits = m.groups()
    col = col_letters_to_index(letters) if letters else None
    row = int(digits) - 1 if digits else None
    return col, row


def parse_range(spec):
    """Parse an A1-notation spec into (min_col, min_row, max_col, max_row),
    0-indexed with EXCLUSIVE max, None = unbounded. Supports A1:K50, A:C,
    2:10, A1: (open end), :K50, and a single cell like A1."""
    parts = spec.split(":")
    if len(parts) > 2:
        raise ValueError(f"Invalid range: {spec!r} (expected start:end)")
    if len(parts) == 1:
        col, row = parse_range_part(parts[0])
        if col is None and row is None:
            raise ValueError(f"Invalid range: {spec!r}")
        return (
            col,
            row,
            (col + 1) if col is not None else None,
            (row + 1) if row is not None else None,
        )
    s_col, s_row = parse_range_part(parts[0])
    e_col, e_row = parse_range_part(parts[1])
    # A1 end coordinates are inclusive -> convert to exclusive
    return (
        s_col,
        s_row,
        (e_col + 1) if e_col is not None else None,
        (e_row + 1) if e_row is not None else None,
    )


def slice_grid(rows, rng):
    """Apply (min_col, min_row, max_col, max_row) to the grid.
    Returns (sliced_rows, offset) where offset is the number of rows
    dropped from the top (original 0-indexed position of sliced_rows[0])."""
    min_col, min_row, max_col, max_row = rng
    start_row = min_row or 0
    end_row = max_row if max_row is not None else len(rows)
    end_row = min(max(end_row, start_row), len(rows))
    start_col = min_col or 0
    sliced = [row[start_col:max_col] for row in rows[start_row:end_row]]
    return sliced, start_row


def select_header_and_data(rows, offset=0, skip_rows=0, header_row=None):
    """Return (header, data_rows) from a (possibly sliced) grid.
    header_row is 1-indexed and ABSOLUTE in the sheet; offset is the number
    of rows dropped from the front by --range. skip_rows is relative to the
    sliced grid."""
    if header_row is not None:
        h_idx = header_row - 1 - offset
        if h_idx < 0 or h_idx >= len(rows):
            raise ValueError(
                f"--header-row {header_row} is outside the selected region "
                f"(grid has {len(rows)} rows)"
            )
        return rows[h_idx], rows[h_idx + 1 :]
    if skip_rows:
        rows = rows[skip_rows:]
        if not rows:
            raise ValueError(f"--skip-rows {skip_rows} leaves no rows")
    # Preserve legacy behavior: leading empty rows are ignored for
    # default header detection.
    while rows and _is_empty_row(rows[0]):
        rows = rows[1:]
    if not rows:
        return None, []
    return rows[0], rows[1:]


def load_rows_to_sqlite(conn, table_name, header, data_rows):
    headers = unique_headers(header)
    width = len(headers)
    col_defs = ", ".join(f'"{h}" TEXT' for h in headers)
    placeholders = ", ".join("?" for _ in headers)

    cur = conn.cursor()
    cur.execute(f'DROP TABLE IF EXISTS "{table_name}";')
    cur.execute(f'CREATE TABLE "{table_name}" ({col_defs});')

    data_rows = [r for r in data_rows if not _is_empty_row(r)]
    data_rows_padded = [
        ["" if (i >= len(r) or r[i] is None) else str(r[i]) for i in range(width)]
        for r in data_rows
    ]
    if data_rows_padded:
        cur.executemany(f'INSERT INTO "{table_name}" VALUES ({placeholders});', data_rows_padded)
    conn.commit()
    print(f"Imported table '{table_name}' ({len(data_rows_padded)} rows, {width} cols)")


def read_xlsx(path):
    import openpyxl
    wb = openpyxl.load_workbook(path, data_only=True, read_only=True)
    sheets = []
    for name in wb.sheetnames:
        ws = wb[name]
        rows = [list(row) for row in ws.iter_rows(values_only=True)]
        sheets.append((name, rows))
    wb.close()
    return sheets


def read_ods(path):
    from odf.opendocument import load
    from odf.table import Table, TableCell, TableRow
    from odf.teletype import extractText

    doc = load(path)
    sheets = []
    for sheet in doc.spreadsheet.getElementsByType(Table):
        name = sheet.getAttribute("name") or "sheet"
        rows = []
        for tr in sheet.getElementsByType(TableRow):
            row_vals = []
            for tc in tr.getElementsByType(TableCell):
                repeat = int(tc.getAttribute("numbercolumnsrepeated") or 1)
                text = extractText(tc)
                if repeat > 1 and text == "":
                    row_vals.extend([""] * min(repeat, 256))
                else:
                    row_vals.extend([text] * repeat)
            while row_vals and row_vals[-1] == "":
                row_vals.pop()
            rows.append(row_vals)
        sheets.append((name, rows))
    return sheets


def convert_legacy_xls_to_ods(xls_path, temp_dir):
    profile_dir = os.path.join(temp_dir, "lo_profile")
    subprocess.run(
        [
            "soffice",
            "--headless",
            f"-env:UserInstallation=file://{profile_dir}",
            "--convert-to",
            "ods",
            "--outdir",
            temp_dir,
            xls_path,
        ],
        check=True,
        stdout=subprocess.DEVNULL,
    )
    base = os.path.splitext(os.path.basename(xls_path))[0]
    return os.path.join(temp_dir, f"{base}.ods")


def main():
    parser = argparse.ArgumentParser(
        prog="import-sheet.py",
        description="Import a spreadsheet (.xlsx, .ods, .xls, .csv) into SQLite tables.",
        epilog=(
            "Region flags apply to every sheet imported. --header-row is absolute "
            "(1-indexed sheet row); --skip-rows is relative to the sheet or --range "
            "window. --skip-rows and --header-row are mutually exclusive."
        ),
    )
    parser.add_argument("file", help="Input file: .xlsx, .ods, .xls, or .csv")
    parser.add_argument(
        "db_path", nargs="?", default="/tmp/work.db", help="SQLite database path (default: /tmp/work.db)"
    )
    parser.add_argument(
        "table_name", nargs="?", default=None, help="Table name override (single-sheet files/CSV only)"
    )
    parser.add_argument(
        "--skip-rows", type=int, default=0, metavar="N",
        help="drop the first N rows before header detection (title rows above the header)",
    )
    parser.add_argument(
        "--header-row", type=int, metavar="N",
        help="use row N (1-indexed, absolute in the sheet) as the header row",
    )
    parser.add_argument(
        "--range", dest="range_spec", metavar="SPEC",
        help="import only an A1-notation region (inclusive ends), e.g. B2:K50, A:C, 2:10, A1",
    )
    args = parser.parse_args()

    if args.skip_rows and args.header_row is not None:
        parser.error("--skip-rows and --header-row are mutually exclusive")
    if args.skip_rows < 0:
        parser.error("--skip-rows must be >= 0")
    if args.header_row is not None and args.header_row < 1:
        parser.error("--header-row is 1-indexed and must be >= 1")

    rng = None
    if args.range_spec:
        try:
            rng = parse_range(args.range_spec)
        except ValueError as exc:
            parser.error(str(exc))

    input_path = args.file
    if not os.path.isfile(input_path):
        print(f"Error: File not found: {input_path}", file=sys.stderr)
        sys.exit(1)

    ext = os.path.splitext(input_path)[1].lower()
    temp_dir = None
    try:
        if ext == ".xls":
            temp_dir = tempfile.mkdtemp(prefix="lo_xls_")
            ods_path = convert_legacy_xls_to_ods(input_path, temp_dir)
            sheets = read_ods(ods_path)
        elif ext == ".xlsx":
            sheets = read_xlsx(input_path)
        elif ext == ".ods":
            sheets = read_ods(input_path)
        elif ext == ".csv":
            with open(input_path, newline="", encoding="utf-8-sig") as f:
                sheets = [(os.path.splitext(os.path.basename(input_path))[0], list(csv.reader(f)))]
        else:
            print(f"Error: Unsupported extension '{ext}'. Use .ods, .xlsx, .xls, or .csv.", file=sys.stderr)
            sys.exit(1)

        conn = sqlite3.connect(args.db_path)
        used_names = set()
        for idx, (sheet_name, rows) in enumerate(sheets, 1):
            offset = 0
            if rng:
                rows, offset = slice_grid(rows, rng)
            try:
                header, data = select_header_and_data(
                    rows, offset=offset, skip_rows=args.skip_rows, header_row=args.header_row
                )
            except ValueError as exc:
                print(f"Error in sheet '{sheet_name}': {exc}", file=sys.stderr)
                sys.exit(1)
            if header is None:
                print(f"Skipping empty sheet -> {sanitize_table_name(sheet_name, idx)}")
                continue
            if args.table_name and len(sheets) == 1:
                tbl = args.table_name
            else:
                tbl = sanitize_table_name(sheet_name, idx)
                if tbl in used_names:
                    tbl = f"{tbl}_{idx}"
            used_names.add(tbl)
            load_rows_to_sqlite(conn, tbl, header, data)
        conn.close()
        print(f"Database ready: {args.db_path}")
    finally:
        if temp_dir:
            shutil.rmtree(temp_dir, ignore_errors=True)


if __name__ == "__main__":
    main()