#!/usr/bin/env python3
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


def load_rows_to_sqlite(conn, table_name, rows):
    rows = [r for r in rows if any(cell is not None and str(cell).strip() != "" for cell in r)]
    if not rows:
        print(f"Skipping empty sheet -> {table_name}")
        return

    headers = unique_headers(rows[0])
    width = len(headers)
    col_defs = ", ".join(f'"{h}" TEXT' for h in headers)
    placeholders = ", ".join("?" for _ in headers)

    cur = conn.cursor()
    cur.execute(f'DROP TABLE IF EXISTS "{table_name}";')
    cur.execute(f'CREATE TABLE "{table_name}" ({col_defs});')

    data_rows = []
    for r in rows[1:]:
        padded = [
            "" if (i >= len(r) or r[i] is None) else str(r[i])
            for i in range(width)
        ]
        data_rows.append(padded)

    if data_rows:
        cur.executemany(f'INSERT INTO "{table_name}" VALUES ({placeholders});', data_rows)
    conn.commit()
    print(f"Imported table '{table_name}' ({len(data_rows)} rows, {width} cols)")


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
    if len(sys.argv) < 2:
        print(f"Usage: {sys.argv[0]} <file.ods|file.xlsx|file.xls|file.csv> [db_path] [table_name]", file=sys.stderr)
        sys.exit(1)

    input_path = sys.argv[1]
    db_path = sys.argv[2] if len(sys.argv) >= 3 else "/tmp/work.db"
    override_table = sys.argv[3] if len(sys.argv) >= 4 else None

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

        conn = sqlite3.connect(db_path)
        used_names = set()
        for idx, (sheet_name, rows) in enumerate(sheets, 1):
            if override_table and len(sheets) == 1:
                tbl = override_table
            else:
                tbl = sanitize_table_name(sheet_name, idx)
                if tbl in used_names:
                    tbl = f"{tbl}_{idx}"
            used_names.add(tbl)
            load_rows_to_sqlite(conn, tbl, rows)
        conn.close()
        print(f"Database ready: {db_path}")
    finally:
        if temp_dir:
            shutil.rmtree(temp_dir, ignore_errors=True)


if __name__ == "__main__":
    main()
