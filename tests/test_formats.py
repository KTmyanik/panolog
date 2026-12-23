"""Farklı yapıştır: tablo okuma ve biçim dönüştürme."""
import pytest

from panolog import formats
from panolog.transforms import TransformError

EXCEL = (
    "MUSTERI_NO\tAD_SOYAD\tKREDI_LIMIT\tACILIS_TAR\r\n"
    "100234\tAyşe Demir\t15.000,00\t01.12.2026\r\n"
    "100235\tCan O'Brien\t7.500,50\t28.11.2026\r\n"
)


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("15.000,00", "15000.00"),
        ("1.250,00-", "-1250.00"),
        ("-42", "-42"),
        ("7500.5", "7500.5"),
        ("1.250", "1250"),  # Türkçe binlik ayıracı
        ("12,874.35", "12874.35"),
        ("0", "0"),
        ("0,5", "0.5"),
        ("0.125", "0.125"),  # sıfırla başlayan grup binlik olamaz
        ("00123", None),  # numara: metin kalmalı
        ("12a", None),
        ("", None),
        ("-5-", None),
    ],
)
def test_parse_number(value, expected):
    assert formats.parse_number(value) == expected


def test_parse_date():
    assert formats.parse_date("1.12.2026") == ("01.12.2026", "DD.MM.YYYY")
    assert formats.parse_date("2026-12-01") == ("2026-12-01", "YYYY-MM-DD")
    assert formats.parse_date("32.01.2026") is None


def test_sql_identifier():
    assert formats.sql_identifier("Müşteri No", "K") == "MUSTERI_NO"
    assert formats.sql_identifier("  ", "KOLON1") == "KOLON1"
    assert formats.sql_identifier("2025 tutar", "K") == "C_2025_TUTAR"


def test_excel_range_to_insert():
    table = formats.parse_table(EXCEL)
    assert table is not None and table.has_header and table.width == 4
    sql = formats.to_sql_insert(table, "test_musteri")
    lines = sql.splitlines()
    assert lines[0] == (
        "INSERT INTO TEST_MUSTERI (MUSTERI_NO, AD_SOYAD, KREDI_LIMIT, ACILIS_TAR) VALUES "
        "(100234, 'Ayşe Demir', 15000.00, TO_DATE('01.12.2026', 'DD.MM.YYYY'));"
    )
    assert "'Can O''Brien'" in lines[1] and "7500.50" in lines[1]


def test_insert_keeps_leading_zero_and_nulls():
    table = formats.parse_table("KOD\tACIKLAMA\n00123\t\n00456\tx\n")
    sql = formats.to_sql_insert(table, "T")
    assert "('00123', NULL)" in sql and "('00456', 'x')" in sql


def test_headerless_table_gets_generic_columns():
    table = formats.parse_table("100\t200\n300\t400\n")
    assert table is not None and not table.has_header
    assert "(KOLON1, KOLON2) VALUES (100, 200)" in formats.to_sql_insert(table, "T")


def test_duplicate_headers_are_made_unique():
    table = formats.parse_table("Ad\tAd\tTutar\nx\ty\t1\n")
    assert formats.column_names(table) == ["AD", "AD_2", "TUTAR"]


def test_tab_indented_code_is_not_a_table():
    code = "def f():\n\treturn 1\n\nx = f()\n"
    assert formats.parse_table(code) is None
    assert formats.parse_table("\tbir\n\tiki\n") is None


def test_markdown_table_parsing_and_word_output():
    md = (
        "| Senaryo | Beklenen | Sonuç |\n"
        "|---|---|---|\n"
        "| Limit altı havale | Başarılı | Geçti |\n"
        "| Limit üstü havale | Uyarı | **Kaldı** |\n"
    )
    table = formats.parse_table(md)
    assert table.header == ["Senaryo", "Beklenen", "Sonuç"]
    assert table.body[1] == ["Limit üstü havale", "Uyarı", "Kaldı"]
    keys = [a.key for a in formats.available(md)]
    assert "word" in keys and "markdown" not in keys  # zaten Markdown
    result = formats.convert("word", md)
    assert result.html.startswith("<table") and "<th" in result.html
    assert "Limit altı havale\tBaşarılı\tGeçti" in result.text


def test_html_table_from_web():
    html = (
        "<html><body><p>Kurlar</p><table><tr><th>Döviz</th><th>Alış</th></tr>"
        "<tr><td>USD</td><td>34,5120</td></tr><tr><td>EUR&nbsp;</td><td>36,9020</td></tr>"
        "</table></body></html>"
    )
    table = formats.parse_table("Döviz Alış\nUSD 34,5120", html)
    assert table.rows == [["Döviz", "Alış"], ["USD", "34,5120"], ["EUR", "36,9020"]]
    keys = [a.key for a in formats.available("Döviz Alış", html)]
    assert {"sql_insert", "markdown", "tsv", "csv", "word"} <= set(keys)
    md = formats.convert("markdown", "x", html).text
    assert md.splitlines()[1].endswith("-:|") or ":" in md.splitlines()[1]


def test_html_colspan_and_nested_tables():
    html = (
        "<table><tr><td colspan='2'>Başlık</td></tr><tr><td>a</td>"
        "<td><table><tr><td>iç</td></tr></table>b</td></tr></table>"
    )
    table = formats.parse_table(None, html)
    assert table.rows == [["Başlık", ""], ["a", "b"]]


def test_sql_in_numbers_unquoted_and_deduplicated():
    assert formats.to_sql_in(["100234", "100235", "100234"]) == "(100234, 100235)"
    assert formats.to_sql_in(["A1", "B'2"]) == "('A1', 'B''2')"
    with pytest.raises(TransformError):
        formats.to_sql_in([])


def test_sql_in_splits_over_oracle_limit():
    values = [str(i) for i in range(1, 2502)]
    out = formats.to_sql_in(values, "MUSTERI_NO")
    assert out.count("MUSTERI_NO IN (") == 3
    assert out.startswith("(MUSTERI_NO IN (1, 2,") and out.endswith("2501))")


def test_single_column_with_header_from_excel():
    text = "MUSTERI_NO\r\n100234\r\n100235\r\n100241\r\n"
    assert formats.parse_values(text) == ["100234", "100235", "100241"]
    actions = {a.key: a for a in formats.available(text)}
    assert actions["sql_in"].detail == "3 değer"
    assert "sql_insert" not in actions
    assert formats.convert("sql_in", text).text == "(100234, 100235, 100241)"


def test_plain_text_offers_nothing():
    assert formats.available("Merhaba dünya") == []
    assert formats.available("tek satır\nikinci satır") == []
    assert formats.available("A-101\nB-202")[0].key == "sql_in"


def test_tsv_and_csv_quoting():
    table = formats.Table(rows=[["a;b", 'c"d'], ["x", "y"]], has_header=True)
    assert formats.to_csv(table) == '"a;b";"c""d"\r\nx;y'
    assert formats.to_tsv(table) == 'a;b\t"c""d"\nx\ty'


def test_markdown_table_output_aligns_numbers():
    table = formats.parse_table("Ad\tTutar\nx\t1.250,00\nuzun ad\t5\n")
    md = formats.to_markdown(table).splitlines()
    assert md[0] == "| Ad      |    Tutar |"
    assert md[1] == "| ------- | -------: |"
    assert md[2] == "| x       | 1.250,00 |"


def test_html_output_escapes_cells():
    table = formats.Table(rows=[["<b>", "x"], ["a&b", "1"]], has_header=True)
    html = formats.to_html_table(table)
    assert "&lt;b&gt;" in html and "a&amp;b" in html and "<b>" not in html


AI_ANSWER = """## Test planı

Aşağıdaki adımlar **UAT** ortamında yapılacak:

1. Limit altı havale
2. Limit üstü havale
   - uyarı `HATA-4012` olmalı

| Senaryo | Sonuç |
|---|---|
| A | Geçti |

```sql
select * from t where a < 1;
```
"""


def test_markdown_document_to_word_html():
    assert formats.looks_like_markdown(AI_ANSWER)
    assert [a.key for a in formats.available(AI_ANSWER)] == ["md_word"]
    result = formats.convert("md_word", AI_ANSWER)
    html = result.html
    assert "<h2>Test planı</h2>" in html
    assert "<b>UAT</b>" in html
    assert "<ol><li>Limit altı havale</li><li>Limit üstü havale</li><ul><li>" in html
    assert "<code>HATA-4012</code>" in html
    assert "<table" in html and "Geçti" in html
    assert "select * from t where a &lt; 1;" in html
    assert "**" not in result.text and "## " not in result.text


def test_plain_prose_is_not_markdown():
    assert not formats.looks_like_markdown("Toplantı 14:00'te. Lütfen gelin.")
    assert not formats.looks_like_markdown("- tek madde")


def test_insert_needs_body_rows():
    table = formats.Table(rows=[["A", "B"]], has_header=True)
    with pytest.raises(TransformError):
        formats.to_sql_insert(table, "T")


@pytest.mark.parametrize(
    ("values", "expected"),
    [
        (["0.125", "1.5", "2.375"], "(0.125, 1.5, 2.375)"),  # 1.5 noktanın ondalık olduğunu gösterir
        (["12,874.35", "1,250"], "(12874.35, 1250)"),
        (["1.250", "0,5"], "(1250, 0.5)"),  # Türkçe: nokta binlik
        (["1.250.000", "2.375"], "(1250000, 2375)"),
        (["1.250", "2.375"], "(1250, 2375)"),  # ipucu yok: Türkçe varsayılır
        (["1.5", "0,5", "2.375"], "(1.5, 0.5, 2375)"),  # çelişki: Türkçe varsayılır
    ],
)
def test_ambiguous_numbers_follow_their_column(values, expected):
    assert formats.to_sql_in(values) == expected


def test_insert_decides_decimal_mark_per_column():
    table = formats.parse_table("Kod\tOran\tTutar\nA\t1.5\t1.250\nB\t2.375\t7,5\n")
    sql = formats.to_sql_insert(table, "T")
    assert "('A', 1.5, 1250)" in sql and "('B', 2.375, 7.5)" in sql


def test_insert_keeps_schema_prefix():
    table = formats.parse_table("Ad\tNo\nx\t1\n")
    assert formats.to_sql_insert(table, "sema.müşteri").startswith("INSERT INTO SEMA.MUSTERI (")
    assert formats.to_sql_insert(table, " . ").startswith("INSERT INTO TABLO_ADI (")


def test_impossible_dates_stay_text():
    assert formats.parse_date("31.02.2026") is None
    assert formats.parse_date("2026-02-29") is None
    assert formats.parse_date("29.02.2028") == ("29.02.2028", "DD.MM.YYYY")
    table = formats.parse_table("Ad\tTarih\nx\t31.02.2026\n")
    assert "TO_DATE" not in formats.to_sql_insert(table, "T")


def test_excel_cell_with_line_break():
    text = 'Ad\tNot\r\nAli\t"ilk ""satır""\nikinci"\r\nVeli\t5" boru\r\n'
    table = formats.parse_table(text)
    assert table.rows == [["Ad", "Not"], ["Ali", 'ilk "satır"\nikinci'], ["Veli", '5" boru']]
    assert "sql_insert" in [a.key for a in formats.available(text)]
    assert formats.parse_table(formats.to_tsv(table)).rows == table.rows
    html = formats.to_html_table(table)
    assert "same-cell" in html and "\n" not in html
