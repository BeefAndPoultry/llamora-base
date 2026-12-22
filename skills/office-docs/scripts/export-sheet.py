#!/usr/bin/env python3
import csv
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile


def get_tables(conn, requested):
    if requested:
        return requested
    cur = conn.cursor()
    cur.execute(
        "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY rowid;"
    )
    return [r[0] for r in cur.fetchall()]


def fetch_table_data(conn, table_name):
    cur = conn.cursor()
    cur.execute(f'SELECT * FROM "{table_name}";')
    headers = [desc[0] for desc in cur.description]
    rows = cur.fetchall()
    return headers, rows


def write_xlsx(output_path, sheets_data):
    import openpyxl
    wb = openpyxl.Workbook()
    default_sheet = wb.active

    for idx, (sheet_name, headers, rows) in enumerate(sheets_data):
        ws = default_sheet if idx == 0 else wb.create_sheet()
        ws.title = sheet_name[:31]
        ws.append(headers)
        for row in rows:
            ws.append(list(row))

    wb.save(output_path)


def write_ods(output_path, sheets_data):
    from odf.opendocument import OpenDocumentSpreadsheet
    from odf.table import Table, TableCell, TableRow
    from odf.text import P

    doc = OpenDocumentSpreadsheet()
    for sheet_name, headers, rows in sheets_data:
        table = Table(name=sheet_name)
        all_rows = [headers] + [list(r) for r in rows]
        for row in all_rows:
            tr = TableRow()
            for val in row:
                tc = TableCell()
                if isinstance(val, (int, float)) and not isinstance(val, bool):
                    tc.setAttribute("valuetype", "float")
                    tc.setAttribute("value", str(val))
                else:
                    tc.setAttribute("valuetype", "string")
                tc.addElement(P(text="" if val is None else str(val)))
                tr.addElement(tc)
            table.addElement(tr)
        doc.spreadsheet.addElement(table)

    doc.save(output_path)


def write_csv(output_path, sheet_tuple):
    _, headers, rows = sheet_tuple
    with open(output_path, "w", newline="", encoding="utf-8") as f:
        writer = csv.writer(f)
        writer.writerow(headers)
        writer.writerows(rows)


def write_pdf(output_path, sheets_data):
    temp_dir = tempfile.mkdtemp(prefix="lo_pdf_")
    try:
        tmp_ods = os.path.join(temp_dir, "export.ods")
        profile_dir = os.path.join(temp_dir, "lo_profile")
        write_ods(tmp_ods, sheets_data)
        subprocess.run(
            [
                "soffice",
                "--headless",
                f"-env:UserInstallation=file://{profile_dir}",
                "--convert-to",
                "pdf",
                "--outdir",
                temp_dir,
                tmp_ods,
            ],
            check=True,
            stdout=subprocess.DEVNULL,
        )
        shutil.move(os.path.join(temp_dir, "export.pdf"), output_path)
    finally:
        shutil.rmtree(temp_dir, ignore_errors=True)


def main():
    if len(sys.argv) < 3:
        print(f"Usage: {sys.argv[0]} <db_path> <output.ods|output.xlsx|output.csv|output.pdf> [table1 table2 ...]", file=sys.stderr)
        print("  If no table names are given, all tables in the database are exported.", file=sys.stderr)
        sys.exit(1)

    db_path = sys.argv[1]
    output_path = sys.argv[2]
    requested_tables = sys.argv[3:]

    if not os.path.isfile(db_path):
        print(f"Error: Database not found: {db_path}", file=sys.stderr)
        sys.exit(1)

    ext = os.path.splitext(output_path)[1].lower()
    if ext not in (".xlsx", ".ods", ".csv", ".pdf"):
        print(f"Error: Unsupported extension '{ext}'. Use .ods, .xlsx, .csv, or .pdf.", file=sys.stderr)
        sys.exit(1)

    conn = sqlite3.connect(db_path)
    tables = get_tables(conn, requested_tables)
    if not tables:
        print("Error: No tables found to export.", file=sys.stderr)
        sys.exit(1)

    if ext == ".csv" and len(tables) > 1:
        print("Error: CSV export supports only one table. Specify a single table name.", file=sys.stderr)
        sys.exit(1)

    sheets_data = []
    for tbl in tables:
        headers, rows = fetch_table_data(conn, tbl)
        sheets_data.append((tbl, headers, rows))
    conn.close()

    os.makedirs(os.path.dirname(os.path.abspath(output_path)), exist_ok=True)
    if ext == ".xlsx":
        write_xlsx(output_path, sheets_data)
    elif ext == ".ods":
        write_ods(output_path, sheets_data)
    elif ext == ".csv":
        write_csv(output_path, sheets_data[0])
    elif ext == ".pdf":
        write_pdf(output_path, sheets_data)

    print(f"Exported {len(sheets_data)} sheet(s) ({', '.join(tables)}) -> '{output_path}'")


if __name__ == "__main__":
    main()
