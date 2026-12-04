#!/usr/bin/env python3
"""book2txt — convierte un libro .epub o .pdf en un .txt listo para el ereader RSVP.

Se ejecuta en el ordenador (CPython 3.8+), no en la placa. El .txt resultante va a
/sd/books/ de la tarjeta SD.

Qué hace:
  * Extrae el texto en orden de lectura (spine del EPUB / páginas del PDF).
  * Detecta capítulos: índice (nav.xhtml / toc.ncx) en EPUB, marcadores en PDF, y
    si no hay índice, encabezados h1/h2 o líneas tipo "Capítulo 3" / "Chapter 3".
  * Un párrafo por línea, separados por una línea en blanco.
  * Limpieza de PDF: quita cabeceras/pies repetidos y números de página, une
    palabras partidas con guion al final de línea y reconstruye párrafos.
  * Normaliza comillas tipográficas, guiones, puntos suspensivos, ligaduras y
    espacios raros. Por defecto translitera a ASCII (á→a, ñ→n, ¿→?), que es lo
    único que la fuente del dispositivo sabe dibujar; así además ningún carácter
    multibyte queda partido entre dos bloques de lectura de 4096 bytes.

Formato de capítulos (--format):
  plain (por defecto)  línea "# Título del capítulo" — convención de texto plano
                       de la guía del motor RSVP (línea corta que empieza por #).
  rsvp                 directivas "@title", "@author", "@chapter <título>",
                       "@para" (formato .rsvp de la guía).
  none                 el título del capítulo como un párrafo normal, sin marca.

Dependencias: EPUB solo usa la biblioteca estándar. PDF necesita PyMuPDF
(`pip install pymupdf`, recomendado) o, en su defecto, pypdf (`pip install pypdf`).

Uso:
  python3 tools/book2txt.py libro.epub
  python3 tools/book2txt.py libro.pdf otro.epub -d /Volumes/SD/books
  python3 tools/book2txt.py libro.epub -o mi_libro.txt --format rsvp --keep-unicode
"""

import argparse
import posixpath
import re
import sys
import unicodedata
import zipfile
from collections import Counter
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import unquote
from xml.etree import ElementTree as ET


# --------------------------------------------------------------------------- #
# Modelo intermedio: una lista de ("chapter", título) / ("para", texto)        #
# --------------------------------------------------------------------------- #

class Book:
    def __init__(self, title="", author=""):
        self.title = title
        self.author = author
        self.items = []

    def chapter(self, title):
        title = clean_inline(title)
        if title:
            self.items.append(("chapter", title))

    def para(self, text):
        text = clean_inline(text)
        if text and re.search(r"\w", text):
            self.items.append(("para", text))


# --------------------------------------------------------------------------- #
# Normalización de texto                                                      #
# --------------------------------------------------------------------------- #

_PUNCT_MAP = {
    "‘": "'", "’": "'", "‚": "'", "‛": "'", "′": "'",
    "“": '"', "”": '"', "„": '"', "‟": '"', "″": '"',
    "«": '"', "»": '"', "‹": "'", "›": "'",
    "‐": "-", "‑": "-", "‒": "-", "–": "-", "—": "-",
    "―": "-", "−": "-",
    "…": "...", " ": " ", " ": " ", " ": " ", "​": "",
    "­": "", "﻿": "", "•": "-", "·": ".",
}

# Lo que no se queda en ASCII tras quitar diacríticos.
_ASCII_EXTRA = {
    "¿": "?", "¡": "!", "ß": "ss", "æ": "ae", "Æ": "AE", "œ": "oe", "Œ": "OE",
    "ø": "o", "Ø": "O", "ł": "l", "Ł": "L", "đ": "d", "Đ": "D", "þ": "th",
    "€": "EUR", "£": "GBP", "°": "o", "º": "o", "ª": "a", "×": "x",
}


def clean_inline(text):
    """Normaliza un fragmento de texto a una sola línea."""
    text = unicodedata.normalize("NFKC", text)  # ligaduras ﬁ→fi, etc.
    text = "".join(_PUNCT_MAP.get(ch, ch) for ch in text)
    text = re.sub(r"\s+", " ", text).strip()
    text = re.sub(r"\.{4,}", "...", text)
    return text


def to_ascii(text):
    out = []
    for ch in text:
        if ord(ch) < 128:
            out.append(ch)
        elif ch in _ASCII_EXTRA:
            out.append(_ASCII_EXTRA[ch])
        else:
            base = "".join(c for c in unicodedata.normalize("NFKD", ch)
                           if not unicodedata.combining(c))
            out.append(base if base.isascii() else "")
    return "".join(out)


def _norm_key(text):
    """Forma comparable de un título: sin acentos, minúsculas, solo alfanum."""
    return re.sub(r"[^a-z0-9]+", " ", to_ascii(clean_inline(text)).lower()).strip()


# Línea que parece título de capítulo cuando no hay índice.
_CHAPTER_RE = re.compile(
    r"^(cap[ií]tulo|chapter|parte|part|libro|book|pr[oó]logo|prologue|ep[ií]logo|"
    r"epilogue|introducci[oó]n|introduction)\b[\s\w.:,\-]{0,60}$",
    re.IGNORECASE,
)


# --------------------------------------------------------------------------- #
# EPUB                                                                        #
# --------------------------------------------------------------------------- #

_BLOCK_TAGS = {
    "p", "div", "section", "article", "aside", "blockquote", "li", "ul", "ol",
    "dd", "dt", "dl", "tr", "table", "pre", "figure", "figcaption", "header",
    "footer", "h1", "h2", "h3", "h4", "h5", "h6", "hr", "body",
}
_SKIP_TAGS = {"script", "style", "head", "svg", "math", "sup", "rt", "rp"}
_HEADINGS = {"h1": 1, "h2": 2, "h3": 3, "h4": 4, "h5": 5, "h6": 6}


class _XhtmlText(HTMLParser):
    """XHTML de un capítulo → eventos ("para", texto, nivel_encabezado|0) y
    ("anchor", id) en orden, para poder colocar capítulos que apuntan a #id."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.events = []
        self.buf = []
        self.skip = 0
        self.heading = 0
        self._stack = []

    def _flush(self):
        text = "".join(self.buf)
        self.buf = []
        if text.strip():
            self.events.append(("para", text, self.heading))

    def handle_starttag(self, tag, attrs):
        tag = tag.lower()
        a = dict(attrs)
        etype = (a.get("epub:type") or "") + " " + (a.get("role") or "")
        # Llamadas a notas al pie: el número suelto molesta mucho en RSVP.
        is_note = "noteref" in etype or "doc-noteref" in etype
        if self.skip or tag in _SKIP_TAGS or is_note:
            if tag not in ("br", "img", "hr"):
                self._stack.append((tag, True))
                self.skip += 1
            return
        if tag in _BLOCK_TAGS:
            self._flush()
            if tag in _HEADINGS:
                self.heading = _HEADINGS[tag]
        elif tag == "br":
            self.buf.append(" ")
        for key in ("id", "name"):
            if a.get(key):
                self.events.append(("anchor", a[key]))
        if tag not in ("br", "img", "hr", "meta", "link"):
            self._stack.append((tag, False))

    def handle_startendtag(self, tag, attrs):
        self.handle_starttag(tag, attrs)
        if tag.lower() not in ("br", "img", "hr", "meta", "link"):
            self.handle_endtag(tag)

    def handle_endtag(self, tag):
        tag = tag.lower()
        # Cierra hasta la etiqueta correspondiente (tolera HTML mal anidado).
        if not any(t == tag for t, _ in self._stack):
            return
        while self._stack:
            t, skipped = self._stack.pop()
            if skipped:
                self.skip -= 1
            elif t in _BLOCK_TAGS:
                self._flush()
                if t in _HEADINGS:
                    self.heading = 0
            if t == tag:
                break

    def handle_data(self, data):
        if not self.skip:
            self.buf.append(data)

    def close(self):
        super().close()
        self._flush()


def _xml(zf, name):
    return ET.fromstring(zf.read(name))


def _local(tag):
    return tag.rsplit("}", 1)[-1]


def _find_all(root, name):
    return [el for el in root.iter() if _local(el.tag) == name]


def _text_of(el):
    return "".join(el.itertext())


def _split_href(base_dir, href):
    href = unquote(href)
    path, _, frag = href.partition("#")
    return posixpath.normpath(posixpath.join(base_dir, path)) if path else "", frag


def _epub_toc(zf, opf_dir, manifest, spine_toc_id):
    """Devuelve [(ruta_archivo, fragmento, título), ...] en orden de lectura."""
    entries = []
    # EPUB 3: documento de navegación.
    nav = next((it for it in manifest.values() if "nav" in it["props"].split()), None)
    if nav:
        try:
            root = _xml(zf, nav["path"])
            nav_dir = posixpath.dirname(nav["path"])
            navs = _find_all(root, "nav")
            toc = next((n for n in navs if "toc" in " ".join(
                v for k, v in n.attrib.items() if _local(k) == "type")), navs[0] if navs else None)
            if toc is not None:
                for a in _find_all(toc, "a"):
                    if a.get("href"):
                        path, frag = _split_href(nav_dir, a.get("href"))
                        entries.append((path, frag, _text_of(a)))
        except (ET.ParseError, KeyError):
            entries = []
    # EPUB 2: toc.ncx.
    if not entries:
        ncx = manifest.get(spine_toc_id) or next(
            (it for it in manifest.values() if it["type"] == "application/x-dtbncx+xml"), None)
        if ncx:
            try:
                root = _xml(zf, ncx["path"])
                ncx_dir = posixpath.dirname(ncx["path"])
                for np_ in _find_all(root, "navPoint"):
                    label = next((_text_of(t) for t in _find_all(np_, "text")), "")
                    content = next((c for c in np_ if _local(c.tag) == "content"), None)
                    if content is not None and content.get("src"):
                        path, frag = _split_href(ncx_dir, content.get("src"))
                        entries.append((path, frag, label))
            except (ET.ParseError, KeyError):
                pass
    return [(p, f, clean_inline(t)) for p, f, t in entries if clean_inline(t)]


def read_epub(path):
    zf = zipfile.ZipFile(path)
    container = _xml(zf, "META-INF/container.xml")
    opf_path = next(el.get("full-path") for el in _find_all(container, "rootfile"))
    opf_dir = posixpath.dirname(opf_path)
    opf = _xml(zf, opf_path)

    meta = {}
    for el in opf.iter():
        name = _local(el.tag)
        if name in ("title", "creator") and name not in meta and (el.text or "").strip():
            meta[name] = el.text.strip()
    book = Book(meta.get("title", Path(path).stem), meta.get("creator", ""))

    manifest = {}
    for item in _find_all(opf, "item"):
        manifest[item.get("id")] = {
            "path": posixpath.normpath(posixpath.join(opf_dir, unquote(item.get("href", "")))),
            "type": item.get("media-type", ""),
            "props": item.get("properties", ""),
        }
    spine_el = next(iter(_find_all(opf, "spine")))
    spine = [manifest[ref.get("idref")] for ref in _find_all(spine_el, "itemref")
             if ref.get("idref") in manifest and ref.get("linear", "yes") != "no"]

    toc = _epub_toc(zf, opf_dir, manifest, spine_el.get("toc"))
    toc_by_file = {}
    for p, frag, title in toc:
        toc_by_file.setdefault(p, []).append((frag, title))

    for doc in spine:
        if "nav" in doc["props"].split():
            continue  # el índice no se lee como texto
        try:
            raw = zf.read(doc["path"]).decode("utf-8", "replace")
        except KeyError:
            continue
        parser = _XhtmlText()
        parser.feed(raw)
        parser.close()

        pending = list(toc_by_file.get(doc["path"], []))
        # Entradas del índice que apuntan al principio del archivo.
        for frag, title in [e for e in pending if not e[0]]:
            book.chapter(title)
        by_anchor = {}
        for frag, title in pending:
            if frag:
                by_anchor.setdefault(frag, []).append(title)

        for ev in parser.events:
            if ev[0] == "anchor":
                for title in by_anchor.pop(ev[1], []):
                    book.chapter(title)
            else:
                _, text, level = ev
                if not toc and level and level <= 2:
                    book.chapter(text)  # sin índice: h1/h2 hacen de capítulo
                else:
                    book.para(text)
        for titles in by_anchor.values():  # anclas que no encontramos
            for title in titles:
                book.chapter(title)
    return book


# --------------------------------------------------------------------------- #
# PDF                                                                         #
# --------------------------------------------------------------------------- #

def _pdf_pages_pymupdf(path):
    try:
        import pymupdf
    except ImportError:
        import fitz as pymupdf  # versiones antiguas de PyMuPDF
    doc = pymupdf.open(path)
    meta = doc.metadata or {}
    pages = []
    for page in doc:
        blocks = []
        for b in page.get_text("blocks", sort=True):
            if b[6] != 0:  # imagen
                continue
            lines = [ln for ln in b[4].splitlines() if ln.strip()]
            if lines:
                blocks.append(lines)
        pages.append(blocks)
    toc = [(lvl, title, pg - 1) for lvl, title, pg in doc.get_toc(simple=True) if pg >= 1]
    return meta.get("title", ""), meta.get("author", ""), pages, toc


def _pdf_pages_pypdf(path):
    from pypdf import PdfReader
    reader = PdfReader(path)
    meta = reader.metadata or {}
    pages = []
    for page in reader.pages:
        text = page.extract_text() or ""
        blocks, cur = [], []
        for ln in text.splitlines():
            if ln.strip():
                cur.append(ln)
            elif cur:
                blocks.append(cur)
                cur = []
        if cur:
            blocks.append(cur)
        pages.append(blocks)

    toc = []

    def walk(items, level):
        for it in items:
            if isinstance(it, list):
                walk(it, level + 1)
            else:
                try:
                    toc.append((level, it.title, reader.get_destination_page_number(it)))
                except Exception:
                    pass
    try:
        walk(reader.outline, 1)
    except Exception:
        pass
    return (getattr(meta, "title", None) or "", getattr(meta, "author", None) or "", pages, toc)


def _strip_headers_footers(pages):
    """Quita números de página y cabeceras/pies: la primera o última línea de la
    página, si es corta y se repite (ignorando números) en muchas páginas."""
    def key(line):
        return re.sub(r"\d+", "#", line.strip().lower())

    def edges(blocks):
        lines = [ln for b in blocks for ln in b]
        return [ln for ln in (lines[:1] + lines[-1:]) if len(ln.strip()) <= 70]

    counts = Counter()
    for blocks in pages:
        counts.update(set(key(ln) for ln in edges(blocks)))
    threshold = max(3, len(pages) * 0.3)
    repeated = {k for k, c in counts.items() if c >= threshold}

    cleaned = []
    for blocks in pages:
        drop = {id(ln) for ln in edges(blocks) if key(ln) in repeated}
        new_blocks = []
        for b in blocks:
            nb = [ln for ln in b
                  if id(ln) not in drop
                  and not re.fullmatch(r"\s*[-–—]?\s*\d{1,4}\s*[-–—]?\s*", ln)]
            if nb:
                new_blocks.append(nb)
        cleaned.append(new_blocks)
    return cleaned


def _join_lines(lines, typical_len):
    """Une las líneas de un bloque en párrafos, deshaciendo guiones de corte."""
    paras, cur = [], ""
    for i, raw in enumerate(lines):
        ln = raw.strip()
        if not cur:
            cur = ln
        elif re.search(r"\w-$", cur) and ln[:1].islower():
            cur = cur[:-1] + ln
        else:
            cur += " " + ln
        nxt = lines[i + 1].strip() if i + 1 < len(lines) else ""
        # Fin de párrafo: línea corta que termina en puntuación final.
        if nxt and len(ln) < typical_len * 0.75 and re.search(r"[.!?:\"')»]$", ln):
            paras.append(cur)
            cur = ""
    if cur:
        paras.append(cur)
    return paras


def read_pdf(path):
    try:
        title, author, pages, toc = _pdf_pages_pymupdf(path)
    except ImportError:
        try:
            title, author, pages, toc = _pdf_pages_pypdf(path)
        except ImportError:
            sys.exit("Para PDF instala PyMuPDF (pip install pymupdf) o pypdf (pip install pypdf).")
    book = Book(title or Path(path).stem, author or "")
    pages = _strip_headers_footers(pages)

    all_lens = [len(ln.strip()) for blocks in pages for b in blocks for ln in b]
    typical = sorted(all_lens)[int(len(all_lens) * 0.8)] if all_lens else 60

    toc_by_page = {}
    for _lvl, t, pg in toc:
        if clean_inline(t):
            toc_by_page.setdefault(pg, []).append(clean_inline(t))

    carry = ""  # párrafo que sigue en la página siguiente
    for pno, blocks in enumerate(pages):
        titles = toc_by_page.get(pno, [])
        title_keys = {_norm_key(t) for t in titles}
        paras = []
        for b in blocks:
            # Una línea de título nunca se pega al párrafo siguiente (pypdf no
            # separa bloques); si es la del índice, el marcador ya la sustituye.
            cur = []
            for ln in b:
                is_title = title_keys and _norm_key(ln) in title_keys
                if is_title or (not toc and _CHAPTER_RE.match(ln.strip())):
                    if cur:
                        paras.extend(_join_lines(cur, typical))
                        cur = []
                    if not is_title:
                        paras.append(ln.strip())
                else:
                    cur.append(ln)
            if cur:
                paras.extend(_join_lines(cur, typical))
        if titles:
            if carry:
                book.para(carry)
                carry = ""
            for t in titles:
                book.chapter(t)
        for i, p in enumerate(paras):
            if not toc and _CHAPTER_RE.match(p.strip()):
                if carry:
                    book.para(carry)
                    carry = ""
                book.chapter(p)
                continue
            if carry:
                # Si la página anterior acabó a mitad de frase, continúa el párrafo.
                if i == 0 and not re.search(r"[.!?:\"')»]$", carry):
                    if re.search(r"\w-$", carry) and p[:1].islower():
                        p = carry[:-1] + p
                    else:
                        p = carry + " " + p
                else:
                    book.para(carry)
                carry = ""
            if i == len(paras) - 1:
                carry = p
            else:
                book.para(p)
    if carry:
        book.para(carry)
    return book


# --------------------------------------------------------------------------- #
# Salida                                                                      #
# --------------------------------------------------------------------------- #

def _dedupe_headings(items):
    """El título suele repetirse como encabezado justo después del marcador de
    capítulo ("Capítulo 1" / "El comienzo"); lo quitamos para no leerlo dos veces.
    También fusiona capítulos vacíos consecutivos (índices anidados)."""
    out = []
    i = 0
    while i < len(items):
        kind, text = items[i]
        if kind == "chapter":
            # Capítulos sin contenido seguidos de otro capítulo: nos quedamos el último.
            if i + 1 < len(items) and items[i + 1][0] == "chapter":
                i += 1
                continue
            out.append(items[i])
            key = _norm_key(text)
            j = i + 1
            while (j < len(items) and items[j][0] == "para" and len(items[j][1]) <= 80
                   and _norm_key(items[j][1]) and _norm_key(items[j][1]) in key):
                j += 1
            i = j
            continue
        out.append(items[i])
        i += 1
    return out


def render(book, fmt, ascii_only, no_chapters):
    items = _dedupe_headings(book.items)
    if no_chapters:
        items = [it for it in items if it[0] == "para"]
    conv = to_ascii if ascii_only else (lambda s: s)
    lines = []
    if fmt == "rsvp":
        lines.append("@title " + conv(book.title))
        if book.author:
            lines.append("@author " + conv(book.author))
        lines.append("")
    for kind, text in items:
        text = conv(text)
        if kind == "chapter":
            if fmt == "rsvp":
                lines += ["@chapter " + text, ""]
            elif fmt == "plain":
                lines += ["", "# " + text[:62], ""]
            else:
                lines += ["", text, ""]
        else:
            lines += (["@para " + text] if fmt == "rsvp" else [text]) + [""]
    out = "\n".join(lines)
    out = re.sub(r"\n{3,}", "\n\n", out).strip() + "\n"
    return out, sum(1 for k, _ in items if k == "chapter")


def safe_filename(title, author):
    name = to_ascii(clean_inline(title + ("_" + author if author else "")))
    name = re.sub(r"[^A-Za-z0-9]+", "_", name).strip("_")
    return (name[:60] or "libro") + ".txt"


def main(argv=None):
    ap = argparse.ArgumentParser(
        description="Convierte .epub/.pdf a .txt para el ereader RSVP.")
    ap.add_argument("inputs", nargs="+", help="archivos .epub o .pdf")
    ap.add_argument("-o", "--output", help="archivo de salida (solo con una entrada)")
    ap.add_argument("-d", "--outdir", default=".",
                    help="carpeta de salida (p. ej. /Volumes/SD/books)")
    ap.add_argument("--format", choices=("plain", "rsvp", "none"), default="plain",
                    help="cómo marcar los capítulos (por defecto: plain, '# Título')")
    ap.add_argument("--keep-unicode", action="store_true",
                    help="conserva acentos/ñ en UTF-8 en vez de transliterar a ASCII")
    ap.add_argument("--no-chapters", action="store_true", help="no incluir capítulos")
    args = ap.parse_args(argv)

    if args.output and len(args.inputs) > 1:
        ap.error("-o solo se puede usar con un único archivo de entrada")

    for src in args.inputs:
        ext = Path(src).suffix.lower()
        if ext == ".epub":
            book = read_epub(src)
        elif ext == ".pdf":
            book = read_pdf(src)
        else:
            print(f"Saltando {src}: solo .epub o .pdf", file=sys.stderr)
            continue
        text, n_ch = render(book, args.format, not args.keep_unicode, args.no_chapters)
        dest = Path(args.output) if args.output else Path(args.outdir) / safe_filename(
            book.title, book.author)
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_text(text, encoding="utf-8")
        words = len(text.split())
        print(f"{src} → {dest}  ({n_ch} capítulos, {words} palabras, "
              f"~{words // 300} min a 300 wpm)")


if __name__ == "__main__":
    main()
