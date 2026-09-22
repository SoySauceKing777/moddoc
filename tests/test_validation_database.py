"""The PDF extractor, held to the layout the source reports actually use.

The reports caption their tables UNDERNEATH them - "Table 5: Model Version"
is the last line of the block it names, not the first. An extractor that
assumed the caption came first attributed every table's rows to the caption
above it, which is the previous table's name.
"""

from validation_database import IsolatedTable, isolate_tables, parse_values


def _page(number, text):
    return type("Page", (), {"number": number, "text": text})()


def test_a_caption_claims_the_rows_above_it_and_the_pages_they_span():
    pages = [
        _page(1, "Intro\nInstrument FX option\n"),
        _page(2, "Global id 123\nValue from Murex (ZAR)\n12.5\n"
                 "Table 1: Validation Tests\n"
                 "Scenario Date\n2020-01-01\nMurex Pnl\n-4.2\n"
                 "Table 2: Stressed Output\n"),
    ]
    tables = isolate_tables(pages)
    assert [table.caption for table in tables] == [
        "Table 1: Validation Tests", "Table 2: Stressed Output"]
    assert tables[0].page_start == 1 and tables[0].page_end == 2
    assert "Value from Murex" in tables[0].text
    # The second table gets only what follows the first caption.
    assert "Value from Murex" not in tables[1].text
    assert "Murex Pnl" in tables[1].text


def test_a_contents_page_entry_is_not_a_table():
    """A report's index lists every table name. None of those entries is data,
    and promoting them produced hundreds of prose "tables" with no rows."""
    pages = [_page(3, "Index of Tables\n"
                      "Table 4: FX option Input data ......... 11\n")]
    assert isolate_tables(pages) == []


def test_parses_inputs_and_murex_outputs_without_inventing_values():
    table = IsolatedTable(
        "Table 10: FX option",
        """Instrument FX option
Global id 123
Strike price
11
Value from Murex (ZAR)
12.5
Percentage Difference
0.01%""",
        4,
        4,
    )
    rows = parse_values(table)
    by_label = {row["field_name"]: row for row in rows}
    assert by_label["Strike price"]["role"] == "input"
    assert by_label["Value from Murex (ZAR)"]["source_system"] == "Murex"
    assert by_label["Value from Murex (ZAR)"]["value"] == "12.5"
    assert "Percentage Difference" in by_label


def test_a_label_on_its_own_line_is_never_split_into_label_and_value():
    """"Strike price" carries the shorter label "strike" inside it. Splitting
    on that match recorded the field "Strike" with the value "price"."""
    table = IsolatedTable("Table 1: x", "Strike price\n11", 1, 1)
    assert [(r["field_name"], r["value"]) for r in parse_values(table)] == \
        [("Strike price", "11")]


def test_a_value_is_not_invented_when_the_next_line_is_another_label():
    table = IsolatedTable("Table 1: x", "Strike price\nMaturity date\n2020-01-01", 1, 1)
    parsed = {row["field_name"]: row["value"] for row in parse_values(table)}
    assert "Strike price" not in parsed
    assert parsed["Maturity date"] == "2020-01-01"
