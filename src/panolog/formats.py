"""Farklı yapıştır: panodaki tabloyu ya da Markdown'ı hedefin anladığı biçime çevirir.

Saf fonksiyonlar; Qt kullanılmaz. Kaynaklar:
- Excel'den kopyalanan aralık (sekmeyle ayrılmış satırlar)
- Markdown tablosu (AI yanıtları, README'ler)
- Web sayfasından kopyalanan HTML tablosu
Hedefler: SQL INSERT, SQL IN listesi, Markdown tablosu, Word/Excel tablosu (HTML),
Excel hücreleri (sekmeli metin), CSV (;) ve Markdown → Word (HTML).
"""
from __future__ import annotations

import html as _html
import re
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date
from html.parser import HTMLParser

from .transforms import TransformError, ascii_fold

# Oracle bir IN listesinde en fazla 1000 değer kabul eder.
IN_LIST_LIMIT = 1000
MAX_ROWS = 50_000


@dataclass(frozen=True)
class Table:
    rows: list[list[str]]  # başlık dahil, hepsi aynı uzunlukta
    has_header: bool

    @property
    def header(self) -> list[str]:
        return self.rows[0] if self.has_header else []

    @property
    def body(self) -> list[list[str]]:
        return self.rows[1:] if self.has_header else self.rows

    @property
    def width(self) -> int:
        return len(self.rows[0]) if self.rows else 0


@dataclass(frozen=True)
class Pasted:
    """Yapıştırılacak sonuç: düz metin ve isteğe bağlı HTML (Word/Excel biçimli görür)."""

    text: str
    html: str | None = None


# ---- değer çözümleme ---------------------------------------------------------------
_TR_NUMBER = re.compile(r"^(-)?([1-9]\d{0,2}(?:\.\d{3})+|\d+)(,\d+)?(-)?$")
_PLAIN_NUMBER = re.compile(r"^(-)?(\d+)(\.\d+)?(-)?$")
_EN_GROUPED = re.compile(r"^(-)?([1-9]\d{0,2}(?:,\d{3})+)(\.\d+)?(-)?$")
_DATE_TR = re.compile(r"^(\d{1,2})[./](\d{1,2})[./](\d{4})$")
_DATE_ISO = re.compile(r"^(\d{4})-(\d{2})-(\d{2})$")


def _sign(lead: str | None, trail: str | None) -> str:
    if lead and trail:
        return ""  # "-5-" anlamsız; çağıran sayı saymaz
    return "-" if (lead or trail) else ""


def _decimal_mark(value: str) -> str | None:
    """Sayının ondalık ayracı ("." ya da ","); tek başına anlaşılamıyorsa None.

    "1.5" → ".", "0,5" → ",", "1.250.000" → "," (noktalar binlik), "1.250" → None.
    """
    v = value.strip().strip("-")
    dots, commas = v.count("."), v.count(",")
    if dots and commas:
        return "." if v.rfind(".") > v.rfind(",") else ","
    if not dots and not commas:
        return None
    used, other = (".", ",") if dots else (",", ".")
    if dots + commas > 1:
        return other
    whole, frac = v.split(used)
    if len(frac) == 3 and 1 <= len(whole) <= 3 and whole[0] != "0":
        return None
    return used


def column_decimal_mark(values: list[str]) -> str | None:
    """Sütunun ortak ondalık ayracı: "1.5" olan sütunda "2.375" de ondalıktır.

    İpucu yoksa ya da değerler çelişiyorsa None (Türkçe yazım varsayılır).
    """
    marks = {_decimal_mark(v) for v in values if parse_number(v) is not None} - {None}
    return marks.pop() if len(marks) == 1 else None


def parse_number(value: str, decimal_mark: str | None = None) -> str | None:
    """Türkçe ya da düz biçimli sayıyı SQL'in anladığı biçime çevirir; sayı değilse None.

    "15.000,00" → "15000.00", "1.250,00-" → "-1250.00", "7500.5" → "7500.5".
    Başında sıfır olan değerler ("00123") metin sayılır, çünkü numara olabilirler.
    "1.250" gibi iki anlama gelen değerlerde `decimal_mark` belirler; verilmezse Türkçe
    yazım varsayılır (1250).
    """
    v = value.strip().replace("\u00a0", "").replace(" ", "")
    if not v:
        return None
    digits = v.lstrip("-")
    if len(digits) > 1 and digits[0] == "0" and digits[1].isdigit():
        return None
    patterns = [(_TR_NUMBER, "."), (_PLAIN_NUMBER, ""), (_EN_GROUPED, ",")]
    if decimal_mark == ".":
        patterns.append(patterns.pop(0))
    for pattern, thousands in patterns:
        m = pattern.match(v)
        if not m:
            continue
        lead, whole, frac, trail = m.groups()
        if lead and trail:
            return None
        whole = whole.replace(thousands, "") if thousands else whole
        frac = ("." + frac[1:]) if frac else ""
        return _sign(lead, trail) + whole + frac
    return None


def _is_real_date(year: int, month: int, day: int) -> bool:
    try:
        date(year, month, day)
    except ValueError:  # ör. 31.02.2026
        return False
    return True


def parse_date(value: str) -> tuple[str, str] | None:
    """Tarihi (değer, Oracle biçimi) olarak döner: ("01.12.2026", "DD.MM.YYYY")."""
    v = value.strip()
    m = _DATE_TR.match(v)
    if m:
        d, mo, y = (int(x) for x in m.groups())
        if _is_real_date(y, mo, d):
            return f"{d:02d}.{mo:02d}.{y}", "DD.MM.YYYY"
    m = _DATE_ISO.match(v)
    if m:
        y, mo, d = (int(x) for x in m.groups())
        if _is_real_date(y, mo, d):
            return v, "YYYY-MM-DD"
    return None


def _column_kind(values: list[str]) -> str:
    """'number', 'date' ya da 'text'. Boş hücreler türü etkilemez."""
    filled = [v for v in values if v.strip()]
    if not filled:
        return "text"
    if all(parse_number(v) is not None for v in filled):
        return "number"
    if all(parse_date(v) is not None for v in filled):
        return "date"
    return "text"


def sql_literal(value: str, kind: str, decimal_mark: str | None = None) -> str:
    v = value.strip()
    if not v:
        return "NULL"
    if kind == "number":
        return parse_number(v, decimal_mark) or "NULL"
    if kind == "date":
        parsed = parse_date(v)
        if parsed:
            return f"TO_DATE('{parsed[0]}', '{parsed[1]}')"
    return "'" + value.replace("'", "''") + "'"


def sql_identifier(name: str, fallback: str) -> str:
    """Başlığı SQL sütun adına çevirir: "Müşteri No" → MUSTERI_NO."""
    folded = ascii_fold(name.strip()).upper()
    ident = re.sub(r"[^A-Z0-9_]+", "_", folded).strip("_")
    if not ident:
        return fallback
    if ident[0].isdigit():
        ident = "C_" + ident
    return ident[:128]


def sql_table_name(name: str) -> str:
    """Tablo adı; şema öneki korunur: "sema.müşteri" → SEMA.MUSTERI."""
    parts = [sql_identifier(p, "") for p in name.split(".")]
    return ".".join(p for p in parts if p) or "TABLO_ADI"


# ---- tablo okuma -------------------------------------------------------------------
def _looks_like_header(first: list[str], rest: list[list[str]]) -> bool:
    if not rest:
        return False
    if any(not c.strip() for c in first):
        return False
    if any(parse_number(c) is not None or parse_date(c) is not None for c in first):
        return False
    # Altında sayı ya da tarih olan bir sütun varsa ilk satır neredeyse kesin başlıktır.
    for i in range(len(first)):
        kind = _column_kind([r[i] for r in rest])
        if kind != "text":
            return True
    # Hepsi metinse: başlık hücreleri kısa olur.
    return all(len(c) <= 40 for c in first)


def _square(rows: list[list[str]]) -> list[list[str]]:
    width = max(len(r) for r in rows)
    return [r + [""] * (width - len(r)) for r in rows]


def _from_tsv(text: str) -> list[list[str]] | None:
    lines = text.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    while lines and not lines[-1].strip():
        lines.pop()
    if not lines or not any("\t" in ln for ln in lines):
        return None
    rows = [ln.split("\t") for ln in lines]
    # Excel her satırı aynı genişlikte verir; sekmeyle girintilenmiş kod böyle değildir.
    if len({len(r) for r in rows}) > 1:
        return _from_quoted_tsv("\n".join(lines))
    if all(not r[0].strip() for r in rows):
        return None
    return [[_unquote_excel(c) for c in r] for r in rows]


_TSV_CELL = re.compile(r'"((?:[^"]|"")*)"(?=[\t\n]|\Z)|([^\t\n]*)')


def _from_quoted_tsv(text: str) -> list[list[str]] | None:
    """Hücre içinde satır sonu (Alt+Enter) olan Excel aralığı; satırlar eşit değilse None."""
    rows: list[list[str]] = [[]]
    pos = 0
    while True:
        m = _TSV_CELL.match(text, pos)
        quoted, plain = m.groups()
        rows[-1].append(plain if quoted is None else quoted.replace('""', '"'))
        pos = m.end()
        if pos >= len(text):
            break
        if text[pos] == "\n":
            rows.append([])
        pos += 1
    if len({len(r) for r in rows}) > 1 or len(rows[0]) < 2:
        return None
    if all(not r[0].strip() for r in rows):
        return None
    return rows


def _unquote_excel(cell: str) -> str:
    # Excel, içinde satır sonu olan hücreyi tırnak içinde verir.
    if len(cell) >= 2 and cell[0] == cell[-1] == '"':
        return cell[1:-1].replace('""', '"')
    return cell


_MD_SEP = re.compile(r"^\s*\|?\s*:?-{3,}:?\s*(\|\s*:?-{3,}:?\s*)*\|?\s*$")


def _md_cells(line: str) -> list[str]:
    s = line.strip()
    if s.startswith("|"):
        s = s[1:]
    if s.endswith("|") and not s.endswith("\\|"):
        s = s[:-1]
    cells = re.split(r"(?<!\\)\|", s)
    return [c.strip().replace("\\|", "|") for c in cells]


def _find_md_table(lines: list[str], start: int = 0) -> tuple[int, int] | None:
    """İlk Markdown tablosunun (başlangıç, bitiş) satır aralığı."""
    for i in range(start, len(lines) - 1):
        if "|" in lines[i] and _MD_SEP.match(lines[i + 1]):
            end = i + 2
            while end < len(lines) and "|" in lines[end] and lines[end].strip():
                end += 1
            return i, end
    return None


def _from_markdown(text: str) -> list[list[str]] | None:
    lines = text.strip().splitlines()
    span = _find_md_table(lines)
    if span is None or span != (0, len(lines)):
        return None  # yalnızca metnin tamamı tabloysa
    head = _md_cells(lines[0])
    body = [_md_cells(ln) for ln in lines[2:]]
    rows = [head] + body
    if len(head) < 2 and not body:
        return None
    return [[_strip_md_inline(c) for c in r] for r in _square(rows)]


def _strip_md_inline(cell: str) -> str:
    cell = re.sub(r"\*\*(.+?)\*\*|__(.+?)__", lambda m: m.group(1) or m.group(2), cell)
    cell = re.sub(r"(?<![*\w])\*(?!\s)(.+?)(?<!\s)\*(?!\*)", r"\1", cell)
    cell = re.sub(r"`([^`]+)`", r"\1", cell)
    return cell.replace("<br>", " ").strip()


class _TableParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.rows: list[list[str]] = []
        self.depth = 0  # iç içe tabloların yalnızca dıştakini al
        self.done = False
        self._row: list[str] | None = None
        self._cell: list[str] | None = None
        self._span = 1

    def handle_starttag(self, tag, attrs):
        if self.done:
            return
        if tag == "table":
            self.depth += 1
        elif self.depth != 1:
            return
        elif tag == "tr":
            self._row = []
        elif tag in ("td", "th") and self._row is not None:
            self._cell = []
            try:
                self._span = max(1, min(50, int(dict(attrs).get("colspan") or 1)))
            except ValueError:
                self._span = 1
        elif tag == "br" and self._cell is not None:
            self._cell.append(" ")

    def handle_endtag(self, tag):
        if self.done:
            return
        if tag == "table":
            self.depth -= 1
            if self.depth == 0 and self.rows:
                self.done = True
        elif self.depth != 1:
            return
        elif tag in ("td", "th") and self._cell is not None and self._row is not None:
            text = " ".join("".join(self._cell).split())
            self._row.extend([text] + [""] * (self._span - 1))
            self._cell = None
        elif tag == "tr" and self._row is not None:
            if self._row:
                self.rows.append(self._row)
            self._row = None

    def handle_data(self, data):
        if self._cell is not None and self.depth == 1:
            self._cell.append(data)


def _from_html(markup: str) -> list[list[str]] | None:
    if "<table" not in markup.lower():
        return None
    parser = _TableParser()
    try:
        parser.feed(markup)
        parser.close()
    except Exception:  # bozuk HTML: tablo yok say
        return None
    rows = parser.rows
    if not rows or max(len(r) for r in rows) < 2 and len(rows) < 2:
        return None
    return _square(rows)


def parse_table(text: str | None, html: str | None = None) -> Table | None:
    """Metinde (ya da HTML'de) bir tablo varsa çözer. Tek hücre tablo sayılmaz."""
    rows = None
    if text:
        rows = _from_tsv(text) or _from_markdown(text)
    if rows is None and html:
        rows = _from_html(html)
    if not rows or len(rows) > MAX_ROWS:
        return None
    if len(rows) * len(rows[0]) < 2:
        return None
    return Table(rows=rows, has_header=_looks_like_header(rows[0], rows[1:]))


def parse_values(text: str | None, html: str | None = None) -> list[str]:
    """IN listesi için tek sütunluk değerler: tablonun ilk sütunu ya da satırlar."""
    table = parse_table(text, html)
    if table is not None and table.width == 1:
        return [r[0].strip() for r in table.body if r[0].strip()]
    if table is not None:
        return []
    if not text or "\t" in text:
        return []
    values = [ln.strip() for ln in text.splitlines() if ln.strip()]
    return values[1:] if _single_column_header(values) else values


def _single_column_header(values: list[str]) -> bool:
    """Excel'den başlığıyla kopyalanmış tek sütun: ilk satır metin, gerisi sayı/tarih."""
    if len(values) < 3 or len(values[0]) > 40:
        return False
    first = values[0]
    if parse_number(first) is not None or parse_date(first) is not None:
        return False
    return _column_kind(values[1:]) != "text"


# ---- çıktılar ----------------------------------------------------------------------
def column_names(table: Table) -> list[str]:
    if table.has_header:
        names, seen = [], set()
        for i, h in enumerate(table.header, 1):
            name = sql_identifier(h, f"KOLON{i}")
            base, n = name, 2
            while name in seen:
                name, n = f"{base}_{n}", n + 1
            seen.add(name)
            names.append(name)
        return names
    return [f"KOLON{i}" for i in range(1, table.width + 1)]


def to_sql_insert(table: Table, table_name: str = "TABLO_ADI") -> str:
    if not table.body:
        raise TransformError("Tabloda başlıktan başka satır yok.")
    name = sql_table_name(table_name)
    cols = column_names(table)
    columns = [[r[i] for r in table.body] for i in range(table.width)]
    kinds = [_column_kind(c) for c in columns]
    marks = [column_decimal_mark(c) for c in columns]
    col_list = ", ".join(cols)
    lines = []
    for row in table.body:
        if not any(c.strip() for c in row):
            continue
        values = ", ".join(sql_literal(c, k, m) for c, k, m in zip(row, kinds, marks))
        lines.append(f"INSERT INTO {name} ({col_list}) VALUES ({values});")
    return "\n".join(lines)


def to_sql_in(values: list[str], column: str = "KOLON") -> str:
    """(1, 2, 3) — sayılar tırnaksız. 1000'den fazlaysa 'KOLON IN (...) OR KOLON IN (...)'."""
    if not values:
        raise TransformError("Listeye çevrilecek değer yok.")
    kind = _column_kind(values)
    mark = column_decimal_mark(values)
    literals = list(dict.fromkeys(sql_literal(v, kind, mark) for v in values))
    if len(literals) <= IN_LIST_LIMIT:
        return "(" + ", ".join(literals) + ")"
    chunks = [literals[i : i + IN_LIST_LIMIT] for i in range(0, len(literals), IN_LIST_LIMIT)]
    parts = [f"{column} IN (" + ", ".join(c) + ")" for c in chunks]
    return "(" + "\n OR ".join(parts) + ")"


def _md_escape(cell: str) -> str:
    return cell.replace("|", "\\|").replace("\n", " ").strip()


def to_markdown(table: Table) -> str:
    rows = table.rows if table.has_header else [[f"Sütun {i}" for i in range(1, table.width + 1)]] + table.rows
    cells = [[_md_escape(c) for c in r] for r in rows]
    widths = [max(3, *(len(r[i]) for r in cells)) for i in range(table.width)]
    numeric = [_column_kind([r[i] for r in table.body]) == "number" for i in range(table.width)]

    def line(r: list[str]) -> str:
        return "| " + " | ".join(
            c.rjust(w) if num else c.ljust(w) for c, w, num in zip(r, widths, numeric)
        ) + " |"

    sep = "| " + " | ".join(("-" * (w - 1) + ":") if num else "-" * w for w, num in zip(widths, numeric)) + " |"
    return "\n".join([line(cells[0]), sep] + [line(r) for r in cells[1:]])


def to_tsv(table: Table) -> str:
    def cell(c: str) -> str:
        if "\t" in c or "\n" in c or '"' in c:
            return '"' + c.replace('"', '""') + '"'
        return c

    return "\n".join("\t".join(cell(c) for c in r) for r in table.rows)


def to_csv(table: Table, sep: str = ";") -> str:
    """Türkçe Excel'in açtığı CSV: ayraç noktalı virgül."""

    def cell(c: str) -> str:
        if sep in c or '"' in c or "\n" in c:
            return '"' + c.replace('"', '""') + '"'
        return c

    return "\r\n".join(sep.join(cell(c) for c in r) for r in table.rows)


_TABLE_STYLE = "border-collapse:collapse"
_CELL_STYLE = "border:1px solid #999;padding:3px 6px"


def to_html_table(table: Table, inline: Callable[[str], str] | None = None) -> str:
    """Word ve Excel'in gerçek tablo olarak yapıştırdığı HTML."""

    def fmt(cell: str) -> str:
        # Excel, hücre içi satır sonunu yeni satıra bölmesin diye same-cell ister.
        return (inline or _html.escape)(cell).replace(
            "\n", '<br style="mso-data-placement:same-cell">'
        )

    numeric = [_column_kind([r[i] for r in table.body]) == "number" for i in range(table.width)]
    out = [f'<table style="{_TABLE_STYLE}">']
    if table.has_header:
        out.append(
            "<tr>"
            + "".join(f'<th style="{_CELL_STYLE};background:#eee">{fmt(c)}</th>' for c in table.header)
            + "</tr>"
        )
    for r in table.body:
        out.append(
            "<tr>"
            + "".join(
                f'<td style="{_CELL_STYLE}{";text-align:right" if num else ""}">{fmt(c)}</td>'
                for c, num in zip(r, numeric)
            )
            + "</tr>"
        )
    out.append("</table>")
    return "".join(out)


# ---- Markdown → HTML (Word için) --------------------------------------------------
def _md_inline(text: str) -> str:
    codes: list[str] = []

    def keep_code(m: re.Match) -> str:
        codes.append(f"<code>{_html.escape(m.group(1))}</code>")
        return f"\x00{len(codes) - 1}\x00"

    s = re.sub(r"`([^`]+)`", keep_code, text)
    s = _html.escape(s, quote=False)
    s = re.sub(r"\*\*(.+?)\*\*|__(.+?)__", lambda m: f"<b>{m.group(1) or m.group(2)}</b>", s)
    s = re.sub(r"(?<![*\w])\*(?!\s)(.+?)(?<!\s)\*(?!\*)", r"<i>\1</i>", s)
    s = re.sub(r"~~(.+?)~~", r"<s>\1</s>", s)
    s = re.sub(
        r"\[([^\]]+)\]\((https?://[^)\s]+)\)",
        lambda m: f'<a href="{_html.escape(m.group(2))}">{m.group(1)}</a>',
        s,
    )
    return re.sub("\x00(\\d+)\x00", lambda m: codes[int(m.group(1))], s)


_MD_HEADING = re.compile(r"^(#{1,6})\s+(.*?)\s*#*\s*$")
_MD_BULLET = re.compile(r"^(\s*)[-*+]\s+(.*)$")
_MD_ORDERED = re.compile(r"^(\s*)\d+[.)]\s+(.*)$")
_MD_FENCE = re.compile(r"^\s*(```|~~~)")


def looks_like_markdown(text: str | None) -> bool:
    """Metin, Word'e biçimli aktarılmaya değecek Markdown işaretleri içeriyor mu?"""
    if not text or "\t" in text:
        return False
    lines = text.splitlines()
    score = 0
    for ln in lines:
        if _MD_HEADING.match(ln) or _MD_FENCE.match(ln):
            score += 2
        elif _MD_BULLET.match(ln) or _MD_ORDERED.match(ln):
            score += 1
    if _find_md_table(lines) is not None:
        score += 2
    if re.search(r"\*\*[^*\n]+\*\*", text):
        score += 1
    return score >= 2


def markdown_to_html(text: str) -> str:
    lines = text.replace("\r\n", "\n").split("\n")
    out: list[str] = []
    para: list[str] = []
    lists: list[str] = []  # açık liste etiketleri ("ul"/"ol")
    i = 0

    def flush_para() -> None:
        if para:
            out.append("<p>" + "<br>".join(_md_inline(p) for p in para) + "</p>")
            para.clear()

    def close_lists(level: int = 0) -> None:
        while len(lists) > level:
            out.append(f"</{lists.pop()}>")

    while i < len(lines):
        ln = lines[i]
        if _MD_FENCE.match(ln):
            flush_para()
            close_lists()
            fence = _MD_FENCE.match(ln).group(1)
            code = []
            i += 1
            while i < len(lines) and not lines[i].strip().startswith(fence):
                code.append(lines[i])
                i += 1
            out.append(
                '<pre style="font-family:Consolas,monospace;background:#f4f4f4;padding:6px">'
                + _html.escape("\n".join(code))
                + "</pre>"
            )
            i += 1
            continue
        span = _find_md_table(lines, i)
        if span is not None and span[0] == i:
            flush_para()
            close_lists()
            head = _md_cells(lines[i])
            body = [_md_cells(x) for x in lines[i + 2 : span[1]]]
            rows = _square([head] + body)
            out.append(to_html_table(Table(rows=rows, has_header=True), inline=_md_inline))
            i = span[1]
            continue
        m = _MD_HEADING.match(ln)
        if m:
            flush_para()
            close_lists()
            level = len(m.group(1))
            out.append(f"<h{level}>{_md_inline(m.group(2))}</h{level}>")
            i += 1
            continue
        m = _MD_BULLET.match(ln) or _MD_ORDERED.match(ln)
        if m:
            flush_para()
            tag = "ul" if _MD_BULLET.match(ln) else "ol"
            level = len(m.group(1).expandtabs(4)) // 2 + 1
            close_lists(level)
            while len(lists) < level:
                out.append(f"<{tag}>")
                lists.append(tag)
            if lists[-1] != tag:
                out.append(f"</{lists.pop()}>")
                out.append(f"<{tag}>")
                lists.append(tag)
            out.append(f"<li>{_md_inline(m.group(2))}</li>")
            i += 1
            continue
        if re.match(r"^\s*([-*_])\s*(\1\s*){2,}$", ln):
            flush_para()
            close_lists()
            out.append("<hr>")
            i += 1
            continue
        if not ln.strip():
            flush_para()
            close_lists()
            i += 1
            continue
        if ln.startswith(">"):
            flush_para()
            close_lists()
            out.append(f"<blockquote>{_md_inline(ln.lstrip('> '))}</blockquote>")
            i += 1
            continue
        close_lists()
        para.append(ln.strip())
        i += 1
    flush_para()
    close_lists()
    return "".join(out)


def markdown_to_plain(text: str) -> str:
    """HTML'i anlamayan hedefler için: işaretleri atılmış düz metin."""
    s = re.sub(r"^#{1,6}\s+", "", text, flags=re.MULTILINE)
    s = re.sub(r"\*\*(.+?)\*\*|__(.+?)__", lambda m: m.group(1) or m.group(2), s)
    s = re.sub(r"`([^`]+)`", r"\1", s)
    return s


# ---- menü --------------------------------------------------------------------------
@dataclass(frozen=True)
class FormatAction:
    label: str
    key: str  # sql_insert, sql_in, markdown, word, tsv, csv, md_word
    detail: str = ""


def available(text: str | None, html: str | None = None) -> list[FormatAction]:
    """Bu öğeye uyan biçim dönüşümleri; uymayanlar menüde hiç görünmez."""
    actions: list[FormatAction] = []
    table = parse_table(text, html)
    from_markdown = table is not None and text is not None and _from_markdown(text) is not None
    from_tsv = table is not None and text is not None and _from_tsv(text) is not None
    if table is not None and table.width > 1:
        n = len(table.body)
        actions.append(FormatAction("SQL INSERT", "sql_insert", f"{n} satır"))
    values = parse_values(text, html)
    if table is None and not all(len(v) <= 64 and not re.search(r"\s", v) for v in values):
        values = []  # düz satırlar yalnızca numara/kod listesine benziyorsa (cümle değil)
    if len(values) > 1:
        actions.append(FormatAction("SQL IN (…) listesi", "sql_in", f"{len(values)} değer"))
    if table is not None and table.width > 1:
        if not from_markdown:
            actions.append(FormatAction("Markdown tablosu", "markdown"))
        actions.append(FormatAction("Word tablosu", "word"))
        if not from_tsv:
            actions.append(FormatAction("Excel hücreleri", "tsv"))
        actions.append(FormatAction("CSV (;)", "csv"))
    elif table is None and looks_like_markdown(text):
        actions.append(FormatAction("Word'e biçimli (Markdown)", "md_word"))
    return actions


def convert(key: str, text: str | None, html: str | None = None, table_name: str = "") -> Pasted:
    if key == "sql_in":
        values = parse_values(text, html)
        table = parse_table(text, html)
        column = "KOLON"
        if table is not None and table.has_header:
            column = column_names(table)[0]
        elif table is None and text:
            lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
            if _single_column_header(lines):
                column = sql_identifier(lines[0], "KOLON")
        return Pasted(to_sql_in(values, column))
    if key == "md_word":
        source = text or ""
        return Pasted(markdown_to_plain(source), markdown_to_html(source))
    table = parse_table(text, html)
    if table is None:
        raise TransformError("Bu öğede tablo bulunamadı.")
    if key == "sql_insert":
        return Pasted(to_sql_insert(table, table_name or "TABLO_ADI"))
    if key == "markdown":
        return Pasted(to_markdown(table))
    if key == "word":
        return Pasted(to_tsv(table), to_html_table(table))
    if key == "tsv":
        return Pasted(to_tsv(table))
    if key == "csv":
        return Pasted(to_csv(table))
    raise TransformError(f"Bilinmeyen dönüşüm: {key}")
