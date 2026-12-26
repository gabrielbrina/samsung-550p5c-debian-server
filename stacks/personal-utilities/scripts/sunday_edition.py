#!/usr/bin/env python3
"""BRINA Sunday Edition generator (EPUB 3 + PDF weekly reading digest).

Reads:
  1. BrinaBooks catalog.sqlite3 strictly read-only (mode=ro, query_only=ON, trusted_schema=OFF)
     querying only: books(id, title, author, fmt, kind, added)
  2. Optional Readwise highlights CSV inbox (utf-8-sig, <= 32 MiB)

Writes atomically to <output-dir>/BRINA-Sunday-YYYY-MM-DD.{epub,pdf,done}
inside a verified non-symlink mountpoint.
"""

from __future__ import annotations

import argparse
import contextlib
import csv
import dataclasses
import datetime as dt
import html
import os
import sqlite3
import subprocess
import sys
import tempfile
import uuid
import zipfile
from pathlib import Path
from typing import Sequence
from zoneinfo import ZoneInfo

MAX_CSV_BYTES = 32 * 1024 * 1024  # 32 MiB hard ceiling
DEFAULT_TZ = "America/Sao_Paulo"
DEFAULT_EXPECTED_HDD_UUID = "4c9f6700-0ed0-4580-8e8d-cb0e5c272ba7"


@dataclasses.dataclass(frozen=True)
class BookEntry:
    book_id: str
    title: str
    author: str
    fmt: str
    kind: str
    added: str


@dataclasses.dataclass(frozen=True)
class HighlightEntry:
    text: str
    book_title: str
    book_author: str
    highlighted_at: str
    note: str


def log(msg: str) -> None:
    print(f"[brina-sunday] {msg}", file=sys.stderr)


def check_mount_uuid(mount_path: Path, expected_uuid: str) -> None:
    """Verify the filesystem UUID of mount_path matches expected_uuid."""
    res = subprocess.run(
        ["findmnt", "-n", "-o", "UUID", "--target", str(mount_path)],
        check=False,
        capture_output=True,
        text=True,
        timeout=10,
    )
    actual_uuid = res.stdout.strip()
    if res.returncode != 0 or not actual_uuid:
        raise RuntimeError(f"Could not determine UUID for mount {mount_path}")
    if actual_uuid.lower() != expected_uuid.strip().lower():
        raise RuntimeError(
            f"UUID mismatch on {mount_path}: expected {expected_uuid}, got {actual_uuid}"
        )


def validate_output_location(
    output_dir: Path,
    data_mount: Path | None,
    expected_uuid: str | None,
) -> Path:
    """Reject symlinks and enforce that output_dir sits inside a real mountpoint."""
    if output_dir.is_symlink():
        raise RuntimeError(f"Output directory must not be a symlink: {output_dir}")

    if data_mount is not None:
        if data_mount.is_symlink():
            raise RuntimeError(f"Data mount must not be a symlink: {data_mount}")
        if not os.path.ismount(data_mount):
            raise RuntimeError(f"Data mount is not mounted: {data_mount}")
        if expected_uuid:
            check_mount_uuid(data_mount, expected_uuid)

        canon_mount = data_mount.resolve(strict=True)
        canon_out = output_dir.resolve(strict=False)
        try:
            canon_out.relative_to(canon_mount)
        except ValueError as exc:
            raise RuntimeError(
                f"Output directory {canon_out} escapes data mount {canon_mount}"
            ) from exc
    else:
        canon_out = output_dir.resolve(strict=False)

    # Walk existing parents to ensure none are symlinks when anchored to a mount.
    if data_mount is not None:
        cur = output_dir
        while cur != data_mount and cur != cur.parent:
            if cur.is_symlink():
                raise RuntimeError(f"Symlink component rejected in output path: {cur}")
            cur = cur.parent

    canon_out.mkdir(parents=True, exist_ok=True)
    return canon_out


def load_recent_books(
    catalog_db: Path | None,
    limit: int = 25,
) -> tuple[list[BookEntry], bool]:
    """Load recent books from BrinaBooks catalog.sqlite3 strictly read-only.

    Returns (entries, available).
    """
    if catalog_db is None or not catalog_db.exists():
        log(f"BrinaBooks catalog unavailable: {catalog_db}")
        return [], False
    if catalog_db.is_symlink() or not catalog_db.is_file():
        log(f"BrinaBooks catalog is not a regular non-symlink file: {catalog_db}")
        return [], False

    try:
        uri = catalog_db.resolve(strict=True).as_uri() + "?mode=ro"
        with contextlib.closing(sqlite3.connect(uri, uri=True, timeout=10)) as conn:
            conn.execute("PRAGMA query_only = ON")
            conn.execute("PRAGMA trusted_schema = OFF")
            cur = conn.execute(
                """
                SELECT id, title, author, fmt, kind, added
                FROM books
                ORDER BY added DESC, id DESC
                LIMIT ?
                """,
                (limit,),
            )
            rows = cur.fetchall()
    except sqlite3.Error as exc:
        log(f"Failed to read BrinaBooks catalog {catalog_db}: {exc}")
        return [], False

    books = [
        BookEntry(
            book_id=str(row[0] or ""),
            title=str(row[1] or "Untitled").strip(),
            author=str(row[2] or "Unknown").strip(),
            fmt=str(row[3] or "").strip(),
            kind=str(row[4] or "").strip(),
            added=str(row[5] or "").strip(),
        )
        for row in rows
    ]
    return books, True


def load_readwise_highlights(
    csv_path: Path | None,
    limit: int = 40,
) -> tuple[list[HighlightEntry], bool]:
    """Load highlights from a Readwise-format CSV export (utf-8-sig, <= 32 MiB).

    Returns (entries, available).
    """
    if csv_path is None or not csv_path.exists():
        log(f"Readwise CSV unavailable: {csv_path}")
        return [], False
    if csv_path.is_symlink() or not csv_path.is_file():
        log(f"Readwise CSV is not a regular non-symlink file: {csv_path}")
        return [], False

    size = csv_path.stat().st_size
    if size > MAX_CSV_BYTES:
        log(f"Readwise CSV exceeds {MAX_CSV_BYTES} bytes ({size}); skipping.")
        return [], False

    try:
        with csv_path.open("r", encoding="utf-8-sig", newline="") as fh:
            reader = csv.DictReader(fh)
            if not reader.fieldnames:
                log("Readwise CSV has no header row.")
                return [], False
            highlights: list[HighlightEntry] = []
            for row in reader:
                text = (row.get("Highlight") or "").strip()
                if not text:
                    continue
                highlights.append(
                    HighlightEntry(
                        text=text,
                        book_title=(row.get("Book Title") or "Untitled").strip(),
                        book_author=(row.get("Book Author") or "Unknown").strip(),
                        highlighted_at=(row.get("Highlighted at") or "").strip(),
                        note=(row.get("Note") or "").strip(),
                    )
                )
    except (OSError, UnicodeDecodeError, csv.Error) as exc:
        log(f"Failed to read Readwise CSV {csv_path}: {exc}")
        return [], False

    highlights.sort(key=lambda h: h.highlighted_at, reverse=True)
    return highlights[:limit], True


def build_chapter_xhtml(
    edition_date: str,
    books: Sequence[BookEntry],
    highlights: Sequence[HighlightEntry],
    books_available: bool,
    highlights_available: bool,
) -> str:
    """Build strictly escaped XHTML 5 content document for EPUB 3."""
    esc = html.escape
    parts: list[str] = [
        '<?xml version="1.0" encoding="utf-8"?>',
        '<html xmlns="http://www.w3.org/1999/xhtml" xml:lang="en" lang="en">',
        "<head>",
        f"<title>BRINA Sunday Edition — {esc(edition_date)}</title>",
        '<link rel="stylesheet" type="text/css" href="style.css"/>',
        "</head>",
        "<body>",
        f"<h1>BRINA Sunday Edition</h1>",
        f'<p class="subtitle">Week of {esc(edition_date)}</p>',
    ]

    parts.append("<h2>Recently Added Books</h2>")
    if not books_available:
        parts.append('<p class="muted">BrinaBooks catalog was unavailable for this issue.</p>')
    elif not books:
        parts.append('<p class="muted">No books found in the catalog.</p>')
    else:
        parts.append("<ul>")
        for b in books:
            meta = " | ".join(x for x in (b.author, b.fmt, b.kind, b.added) if x)
            parts.append(
                f"<li><strong>{esc(b.title)}</strong>"
                + (f'<br/><span class="meta">{esc(meta)}</span>' if meta else "")
                + "</li>"
            )
        parts.append("</ul>")

    parts.append("<h2>Reading Highlights</h2>")
    if not highlights_available:
        parts.append('<p class="muted">No Readwise CSV export was provided for this issue.</p>')
    elif not highlights:
        parts.append('<p class="muted">No highlights found in the CSV export.</p>')
    else:
        for h in highlights:
            parts.append("<blockquote>")
            parts.append(f"<p>{esc(h.text)}</p>")
            attr = f"{h.book_title} — {h.book_author}"
            if h.highlighted_at:
                attr += f" ({h.highlighted_at})"
            parts.append(f'<p class="meta">{esc(attr)}</p>')
            if h.note:
                parts.append(f'<p class="note"><strong>Note:</strong> {esc(h.note)}</p>')
            parts.append("</blockquote>")

    parts.extend(["</body>", "</html>"])
    return "\n".join(parts)


def write_epub(
    target_path: Path,
    edition_date: str,
    books: Sequence[BookEntry],
    highlights: Sequence[HighlightEntry],
    books_available: bool,
    highlights_available: bool,
) -> None:
    """Create a valid EPUB 3 archive using only Python stdlib."""
    book_uid = f"urn:uuid:{uuid.uuid5(uuid.NAMESPACE_DNS, f'brina-sunday-{edition_date}')}"
    modified = dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    chapter_xhtml = build_chapter_xhtml(
        edition_date, books, highlights, books_available, highlights_available
    )
    esc = html.escape

    container_xml = (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<container version="1.0" xmlns="urn:oasis:names:tc:opendocument:xmlns:container">\n'
        "  <rootfiles>\n"
        '    <rootfile full-path="OEBPS/content.opf" media-type="application/oebps-package+xml"/>\n'
        "  </rootfiles>\n"
        "</container>\n"
    )

    content_opf = (
        '<?xml version="1.0" encoding="utf-8"?>\n'
        '<package xmlns="http://www.idpf.org/2007/opf" unique-identifier="uid" version="3.0">\n'
        '  <metadata xmlns:dc="http://purl.org/dc/elements/1.1/">\n'
        f'    <dc:identifier id="uid">{esc(book_uid)}</dc:identifier>\n'
        f"    <dc:title>BRINA Sunday Edition — {esc(edition_date)}</dc:title>\n"
        "    <dc:language>en</dc:language>\n"
        "    <dc:creator>BRINA Home Server</dc:creator>\n"
        f'    <meta property="dcterms:modified">{modified}</meta>\n'
        "  </metadata>\n"
        "  <manifest>\n"
        '    <item id="nav" href="nav.xhtml" media-type="application/xhtml+xml" properties="nav"/>\n'
        '    <item id="chapter" href="chapter.xhtml" media-type="application/xhtml+xml"/>\n'
        '    <item id="style" href="style.css" media-type="text/css"/>\n'
        "  </manifest>\n"
        "  <spine>\n"
        '    <itemref idref="chapter"/>\n'
        "  </spine>\n"
        "</package>\n"
    )

    nav_xhtml = (
        '<?xml version="1.0" encoding="utf-8"?>\n'
        '<html xmlns="http://www.w3.org/1999/xhtml" xmlns:epub="http://www.idpf.org/2007/ops" xml:lang="en">\n'
        "<head><title>Navigation</title></head>\n"
        '<body><nav epub:type="toc" id="toc"><h1>Contents</h1>'
        '<ol><li><a href="chapter.xhtml">Sunday Digest</a></li></ol>'
        "</nav></body></html>\n"
    )

    style_css = (
        "body { font-family: serif; line-height: 1.45; margin: 1.2em; }\n"
        "h1 { margin-bottom: 0.2em; }\n"
        ".subtitle { color: #555; margin-top: 0; }\n"
        ".meta { font-size: 0.85em; color: #555; }\n"
        ".muted { font-style: italic; color: #666; }\n"
        "blockquote { border-left: 3px solid #999; margin: 1em 0; padding-left: 0.9em; }\n"
        ".note { font-size: 0.9em; }\n"
    )

    with zipfile.ZipFile(target_path, "w") as zf:
        # EPUB spec requires mimetype to be first and uncompressed.
        info = zipfile.ZipInfo("mimetype")
        info.compress_type = zipfile.ZIP_STORED
        zf.writestr(info, b"application/epub+zip")
        zf.writestr("META-INF/container.xml", container_xml.encode("utf-8"))
        zf.writestr("OEBPS/content.opf", content_opf.encode("utf-8"))
        zf.writestr("OEBPS/nav.xhtml", nav_xhtml.encode("utf-8"))
        zf.writestr("OEBPS/chapter.xhtml", chapter_xhtml.encode("utf-8"))
        zf.writestr("OEBPS/style.css", style_css.encode("utf-8"))


def _pdf_escape_ascii(text: str) -> str:
    safe = text.encode("latin-1", "replace").decode("latin-1")
    return safe.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")


def _write_fallback_pdf(
    target_path: Path,
    edition_date: str,
    books: Sequence[BookEntry],
    highlights: Sequence[HighlightEntry],
    books_available: bool,
    highlights_available: bool,
) -> None:
    """Minimal valid PDF 1.4 fallback when reportlab is not installed."""
    lines = [f"BRINA Sunday Edition - {edition_date}", "", "Recently Added Books:"]
    if not books_available:
        lines.append("  (BrinaBooks catalog unavailable)")
    elif not books:
        lines.append("  (No books found)")
    else:
        for b in books[:20]:
            lines.append(f"  - {b.title} ({b.author})")

    lines.extend(["", "Reading Highlights:"])
    if not highlights_available:
        lines.append("  (Readwise CSV unavailable)")
    elif not highlights:
        lines.append("  (No highlights found)")
    else:
        for h in highlights[:15]:
            snippet = h.text.replace("\n", " ")[:120]
            lines.append(f"  > {snippet}")
            lines.append(f"    -- {h.book_title} ({h.book_author})")

    stream_ops = ["BT", "/F1 11 Tf", "50 760 Td", "14 TL"]
    for idx, line in enumerate(lines[:48]):
        prefix = "" if idx == 0 else "T* "
        stream_ops.append(f"{prefix}({_pdf_escape_ascii(line)}) Tj")
    stream_ops.append("ET")
    stream = ("\n".join(stream_ops) + "\n").encode("latin-1")

    objs = [
        b"1 0 obj << /Type /Catalog /Pages 2 0 R >> endobj\n",
        b"2 0 obj << /Type /Pages /Kids [3 0 R] /Count 1 >> endobj\n",
        b"3 0 obj << /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents 4 0 R /Resources << /Font << /F1 5 0 R >> >> >> endobj\n",
        f"4 0 obj << /Length {len(stream)} >> stream\n".encode("ascii") + stream + b"endstream endobj\n",
        b"5 0 obj << /Type /Font /Subtype /Type1 /BaseFont /Helvetica >> endobj\n",
    ]

    out = bytearray(b"%PDF-1.4\n")
    offsets = [0]
    for obj in objs:
        offsets.append(len(out))
        out.extend(obj)
    xref_pos = len(out)
    out.extend(f"xref\n0 {len(offsets)}\n".encode("ascii"))
    out.extend(b"0000000000 65535 f \n")
    for off in offsets[1:]:
        out.extend(f"{off:010d} 00000 n \n".encode("ascii"))
    out.extend(
        f"trailer << /Size {len(offsets)} /Root 1 0 R >>\nstartxref\n{xref_pos}\n%%EOF\n".encode("ascii")
    )
    target_path.write_bytes(bytes(out))


def write_pdf(
    target_path: Path,
    edition_date: str,
    books: Sequence[BookEntry],
    highlights: Sequence[HighlightEntry],
    books_available: bool,
    highlights_available: bool,
) -> str:
    """Write PDF using ReportLab + DejaVu Sans when available, else minimal PDF fallback."""
    try:
        from reportlab.lib.pagesizes import A4
        from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
        from reportlab.pdfbase import pdfmetrics
        from reportlab.pdfbase.ttfonts import TTFont
        from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer
        from xml.sax.saxutils import escape as xml_escape
    except ImportError:
        log("reportlab not installed; using minimal stdlib PDF 1.4 fallback.")
        _write_fallback_pdf(
            target_path, edition_date, books, highlights, books_available, highlights_available
        )
        return "fallback"

    font_name = "Helvetica"
    dejavu_path = Path("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf")
    if dejavu_path.is_file():
        pdfmetrics.registerFont(TTFont("DejaVuSans", str(dejavu_path)))
        font_name = "DejaVuSans"

    styles = getSampleStyleSheet()
    title_style = ParagraphStyle("BrinaTitle", parent=styles["Title"], fontName=font_name)
    h2_style = ParagraphStyle("BrinaH2", parent=styles["Heading2"], fontName=font_name)
    body_style = ParagraphStyle(
        "BrinaBody", parent=styles["BodyText"], fontName=font_name, leading=14
    )
    meta_style = ParagraphStyle(
        "BrinaMeta", parent=styles["BodyText"], fontName=font_name, fontSize=8.5, leading=11
    )

    story = [
        Paragraph(xml_escape(f"BRINA Sunday Edition — {edition_date}"), title_style),
        Spacer(1, 10),
        Paragraph("Recently Added Books", h2_style),
    ]

    if not books_available:
        story.append(Paragraph("BrinaBooks catalog was unavailable for this issue.", body_style))
    elif not books:
        story.append(Paragraph("No books found in the catalog.", body_style))
    else:
        for b in books:
            meta = " | ".join(x for x in (b.author, b.fmt, b.kind, b.added) if x)
            story.append(Paragraph(f"<b>{xml_escape(b.title)}</b>", body_style))
            if meta:
                story.append(Paragraph(xml_escape(meta), meta_style))
            story.append(Spacer(1, 4))

    story.append(Spacer(1, 10))
    story.append(Paragraph("Reading Highlights", h2_style))
    if not highlights_available:
        story.append(Paragraph("No Readwise CSV export was provided for this issue.", body_style))
    elif not highlights:
        story.append(Paragraph("No highlights found in the CSV export.", body_style))
    else:
        for h in highlights:
            story.append(Paragraph(xml_escape(h.text), body_style))
            attr = f"{h.book_title} — {h.book_author}"
            if h.highlighted_at:
                attr += f" ({h.highlighted_at})"
            story.append(Paragraph(xml_escape(attr), meta_style))
            if h.note:
                story.append(Paragraph(f"<b>Note:</b> {xml_escape(h.note)}", meta_style))
            story.append(Spacer(1, 6))

    doc = SimpleDocTemplate(str(target_path), pagesize=A4, title=f"BRINA Sunday Edition {edition_date}")
    doc.build(story)
    return "reportlab"


def atomic_write_via_temp(target_path: Path, writer_fn) -> None:
    """Create a sibling temp file, invoke writer_fn(temp_path), then os.replace atomically."""
    fd, tmp_name = tempfile.mkstemp(
        prefix=f".{target_path.name}.",
        suffix=".tmp",
        dir=str(target_path.parent),
    )
    os.close(fd)
    tmp_path = Path(tmp_name)
    try:
        writer_fn(tmp_path)
        os.chmod(tmp_path, 0o640)
        os.replace(tmp_path, target_path)
    except Exception:
        if tmp_path.exists():
            tmp_path.unlink(missing_ok=True)
        raise


def generate_sunday_edition(
    *,
    catalog_db: Path | None,
    readwise_csv: Path | None,
    output_dir: Path,
    edition_date: str | None = None,
    data_mount: Path | None = None,
    expected_uuid: str | None = None,
    force: bool = False,
) -> dict[str, object]:
    """Generate EPUB 3 + PDF + marker atomically. Returns metadata dict."""
    tz = ZoneInfo(DEFAULT_TZ)
    date_str = edition_date or dt.datetime.now(tz).strftime("%Y-%m-%d")
    dt.date.fromisoformat(date_str)  # validate YYYY-MM-DD

    if data_mount is not None and not expected_uuid:
        if os.path.normpath(str(data_mount)) == "/srv/dados":
            expected_uuid = DEFAULT_EXPECTED_HDD_UUID

    canon_out = validate_output_location(output_dir, data_mount, expected_uuid)
    stem = f"BRINA-Sunday-{date_str}"
    epub_path = canon_out / f"{stem}.epub"
    pdf_path = canon_out / f"{stem}.pdf"
    done_path = canon_out / f"{stem}.done"

    if not force and done_path.is_file() and epub_path.is_file() and pdf_path.is_file():
        log(f"Edition {stem} already exists; skipping (use --force to regenerate).")
        return {
            "status": "skipped",
            "date": date_str,
            "epub": str(epub_path),
            "pdf": str(pdf_path),
            "done": str(done_path),
        }

    books, books_ok = load_recent_books(catalog_db)
    highlights, hl_ok = load_readwise_highlights(readwise_csv)

    if not books_ok and not hl_ok:
        raise RuntimeError(
            "Both BrinaBooks catalog and Readwise CSV are unavailable; refusing to publish empty edition."
        )

    pdf_engine: dict[str, str] = {}
    atomic_write_via_temp(
        epub_path,
        lambda p: write_epub(p, date_str, books, highlights, books_ok, hl_ok),
    )
    atomic_write_via_temp(
        pdf_path,
        lambda p: pdf_engine.setdefault(
            "engine",
            write_pdf(p, date_str, books, highlights, books_ok, hl_ok),
        ),
    )

    marker_body = (
        f"date={date_str}\n"
        f"books={len(books)} (available={books_ok})\n"
        f"highlights={len(highlights)} (available={hl_ok})\n"
        f"pdf_engine={pdf_engine.get('engine', 'unknown')}\n"
    )
    atomic_write_via_temp(done_path, lambda p: p.write_text(marker_body, encoding="utf-8"))

    return {
        "status": "generated",
        "date": date_str,
        "epub": str(epub_path),
        "pdf": str(pdf_path),
        "done": str(done_path),
        "books_count": len(books),
        "highlights_count": len(highlights),
        "books_available": books_ok,
        "highlights_available": hl_ok,
        "pdf_engine": pdf_engine.get("engine", "unknown"),
    }


def parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Generate BRINA Sunday Edition EPUB 3 + PDF.")
    parser.add_argument(
        "--catalog-db",
        type=Path,
        default=Path(os.environ.get("BRINABOOKS_CATALOG_DB", "/run/brinabooks-index/catalog.sqlite3")),
    )
    parser.add_argument(
        "--readwise-csv",
        type=Path,
        default=Path(os.environ.get("READWISE_CSV_PATH", "/srv/local/brina-sunday/inbox/readwise.csv")),
    )
    parser.add_argument(
        "--output-dir",
        type=Path,
        default=Path(
            os.environ.get(
                "SUNDAY_OUTPUT_DIR",
                "/srv/dados/compartilhado/kindle/sunday-edition",
            )
        ),
    )
    parser.add_argument("--data-mount", type=Path, default=None)
    parser.add_argument(
        "--expected-uuid",
        default=os.environ.get("EXPECTED_HDD_UUID", "") or None,
    )
    parser.add_argument("--date", dest="edition_date", default=None)
    parser.add_argument("--force", action="store_true")
    return parser.parse_args(argv)


def main(argv: Sequence[str] | None = None) -> int:
    args = parse_args(argv)
    try:
        result = generate_sunday_edition(
            catalog_db=args.catalog_db,
            readwise_csv=args.readwise_csv,
            output_dir=args.output_dir,
            edition_date=args.edition_date,
            data_mount=args.data_mount,
            expected_uuid=args.expected_uuid,
            force=args.force,
        )
    except Exception as exc:
        log(f"ERROR: {exc}")
        return 1

    log(
        f"{result['status'].upper()} {result['date']}: "
        f"epub={result['epub']} pdf={result['pdf']}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
