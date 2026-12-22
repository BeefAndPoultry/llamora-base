#!/usr/bin/env python3
import os
import re
import sys
import zipfile
import xml.etree.ElementTree as ET

def extract_pptx_xml_text(xml_bytes):
    root = ET.fromstring(xml_bytes)
    paragraphs = []
    for p in root.iter("{http://openxmlformats.org}p"):
        runs = [
            t.text for t in p.iter("{http://openxmlformats.org}t")
            if t.text
        ]
        if runs:
            paragraphs.append("".join(runs))
    return "\n".join(paragraphs)

def extract_pptx(input_path):
    chunks = []
    with zipfile.ZipFile(input_path) as z:
        names = set(z.namelist())
        slides = sorted(
            [f for f in names if re.match(r"^ppt/slides/slide\d+\.xml$", f)],
            key=lambda s: int(re.search(r"\d+", s).group()),
        )
        for idx, slide_path in enumerate(slides, 1):
            slide_num = int(re.search(r"\d+", slide_path).group())
            text = extract_pptx_xml_text(z.read(slide_path)).strip()
            block = [f"## Slide {idx}", text] if text else [f"## Slide {idx}"]

            note_path = f"ppt/notesSlides/notesSlide{slide_num}.xml"
            if note_path in names:
                note_txt = extract_pptx_xml_text(z.read(note_path)).strip()
                if note_txt:
                    block.append(f"\n> **Notes:** {note_txt}")
            chunks.append("\n".join(block))
    return "\n\n---\n\n".join(chunks) + "\n"

def extract_odp(input_path):
    from odf.draw import Page
    from odf.opendocument import load
    from odf.presentation import Notes
    from odf.teletype import extractText

    doc = load(input_path)
    chunks = []
    for idx, page in enumerate(doc.presentation.getElementsByType(Page), 1):
        lines = []
        for child in page.childNodes:
            if getattr(child, "qname", None) == Notes.qname:
                continue
            txt = extractText(child).strip()
            if txt:
                lines.append(txt)

        block = [f"## Slide {idx}"]
        if lines:
            block.append("\n".join(lines))

        notes_lines = []
        for note in page.getElementsByType(Notes):
            nt = extractText(note).strip()
            if nt:
                notes_lines.append(nt)
        if notes_lines:
            block.append(f"\n> **Notes:** {' '.join(notes_lines)}")

        chunks.append("\n".join(block))
    return "\n\n---\n\n".join(chunks) + "\n"

def main():
    if len(sys.argv) < 2:
        print(f"Usage: {sys.argv[0]} <deck.pptx|deck.odp> [output.md]", file=sys.stderr)
        sys.exit(1)

    input_path = sys.argv[1]
    if not os.path.isfile(input_path):
        print(f"Error: File not found: {input_path}", file=sys.stderr)
        sys.exit(1)

    basename = os.path.splitext(os.path.basename(input_path))[0]
    output_path = sys.argv[2] if len(sys.argv) >= 3 else f"/tmp/{basename}.md"

    ext = os.path.splitext(input_path)[1].lower()
    if ext == ".pptx":
        md = extract_pptx(input_path)
    elif ext == ".odp":
        md = extract_odp(input_path)
    else:
        print(f"Error: Unsupported extension '{ext}'. Use .pptx or .odp.", file=sys.stderr)
        sys.exit(1)

    os.makedirs(os.path.dirname(os.path.abspath(output_path)), exist_ok=True)
    with open(output_path, "w", encoding="utf-8") as f:
        f.write(md)

    print(f"Extracted '{input_path}' -> '{output_path}'")

if __name__ == "__main__":
    main()
