"""Extract Murex validation tables from PDF validation reports into SQLite.

The extractor is deliberately conservative.  It keeps the isolated source text for
every table and only promotes obvious label/value pairs to structured rows.  This
means the database is useful for benchmarking while remaining auditable when a PDF
has an unusual layout or a value was split across lines by PDF text extraction.

Example:
    python validation_database.py extract \
        --pdf-dir C:\\Users\\...\\SampleDocsRMB \
        --database output\\murex_validation.sqlite

Inspect the extracted tables without changing the database:
    python validation_database.py list --database output\\murex_validation.sqlite
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import sqlite3
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterable, Sequence

from pypdf import PdfReader


TABLE_RE = re.compile(r"(?im)^\s*(Table\s+[^\n:]{1,80}:?[^\n]*)$")
# Four or more dots in a row is a table-of-contents leader, never table data.
DOT_LEADER_RE = re.compile(r"\.{4,}")
ID_RE = re.compile(r"(?i)\b(global\s+id|deal\s+id|trade\s+id)\b\s*[:#]?\s*([A-Za-z0-9_-]+)")
NUMBER_RE = re.compile(
    r"(?<![A-Za-z])[-+]?\(?\d[\d,]*(?:\.\d+)?%?\)?(?:[Ee][-+]?\d+)?"
)

INPUT_RE = re.compile(
    r"(?i)(strike|spot|forward|underlying|volatility|rate|curve|nominal|notional|"
    r"date|expiry|maturity|delivery|currency|put/?call|buy/?sell|amortizing|correlation|"
    r"fixed rate|floating rate|global id|deal id|trade id|instrument|type)"
)
OUTPUT_RE = re.compile(
    r"(?i)(murex|computed|calculated|price|value|pv|pnl|delta|gamma|vega|rho|theta|"
    r"difference|greek|output|scenario)"
)


@dataclass
class PageText:
    number: int
    text: str


@dataclass
class IsolatedTable:
    caption: str
    text: str
    page_start: int
    page_end: int


def _clean(value: str) -> str:
    return re.sub(r"\s+", " ", value.replace("\u00ad", "")).strip(" \t|:")


def read_pages(path: Path) -> list[PageText]:
    reader = PdfReader(str(path), strict=False)
    pages: list[PageText] = []
    for number, page in enumerate(reader.pages, 1):
        try:
            text = page.extract_text() or ""
        except Exception as exc:  # one malformed page must not stop the batch
            text = f"[PDF extraction error: {exc}]"
        pages.append(PageText(number, text.replace("\r\n", "\n").replace("\r", "\n")))
    return pages


def isolate_tables(pages: Sequence[PageText]) -> list[IsolatedTable]:
    """Use numbered table captions as boundaries and retain page provenance.

    These reports caption a table UNDERNEATH it, so a caption claims the text
    between the previous caption and itself - not the text that follows.
    """
    joined = "\n".join(f"\n@@PAGE:{p.number}@@\n{p.text}" for p in pages)
    markers = [(m.start(), int(m.group(1)))
               for m in re.finditer(r"@@PAGE:(\d+)@@", joined)]
    matches = list(TABLE_RE.finditer(joined))
    tables: list[IsolatedTable] = []
    for index, match in enumerate(matches):
        start = matches[index - 1].end() if index else 0
        end = match.end()
        chunk = joined[start:end]
        caption = _clean(match.group(1))
        # A contents entry is a caption, a dot leader and a page number. It
        # names a table; it is not one. Admitting them turned the report's
        # index of tables into hundreds of extra "validation tables".
        if DOT_LEADER_RE.search(caption):
            continue
        page_numbers = [int(n) for n in re.findall(r"@@PAGE:(\d+)@@", chunk)]
        if not page_numbers:
            # A second table finishing on the same page carries no marker of
            # its own. Inheriting the page in effect where the chunk starts
            # keeps it, instead of dropping it for want of provenance.
            inherited = [number for position, number in markers if position <= start]
            if not inherited:
                continue
            page_numbers = [inherited[-1]]
        # A report's contents page can contain table names but normally has no
        # validation anchors.  Keep it only when the chunk looks like real data.
        body = re.sub(r"@@PAGE:\d+@@", "", chunk)
        if not re.search(r"(?i)\b(murex|global id|deal id|computed|calculated|input|output|validation)\b", body):
            continue
        tables.append(IsolatedTable(caption, body.strip(), min(page_numbers), max(page_numbers)))
    return tables


def _source_system(label: str) -> str:
    low = label.lower()
    if "murex" in low or low.startswith("system"):
        return "Murex"
    if any(word in low for word in ("computed", "calculated", "spreadsheet", "replication")):
        return "Independent calculation"
    return "Unspecified"


def _role(label: str) -> str:
    low = label.lower()
    # Output labels explicitly naming a result take precedence over words such as
    # "price" or "value" that can also occur in an input label (e.g. strike price).
    if any(word in low for word in ("murex", "computed", "calculated", "pnl", "difference", "price/spot")):
        return "output"
    if INPUT_RE.search(label):
        return "input"
    if OUTPUT_RE.search(label):
        return "output"
    return "context"


def parse_values(table: IsolatedTable) -> list[dict[str, object]]:
    """Extract conservative rows from a table chunk.

    PDF text extraction frequently places a table label on one line and its value
    on the next.  We support both same-line and next-line values, but do not invent
    a value when the next line is another label or prose.
    """
    lines = [_clean(line) for line in table.text.splitlines()]
    lines = [line for line in lines if line]
    rows: list[dict[str, object]] = []
    record_no = 0
    current_record: dict[str, str] = {}
    labels = re.compile(
        r"(?i)^(instrument|type|global id|deal id|trade id|strike(?: price)?|spot price|"
        r"commodity spot/forward price|forward price|volatility[^:]*|foreign rate|domestic rate|"
        r"risk free rate|nominal|notional|start date|maturity date|expiry date|delivery date|"
        r"value date|calculated value[^:]*|computed value[^:]*|value from murex[^:]*|"
        r"murex pnl[^:]*|computed pnl[^:]*|price/spot[^:]*|percentage difference[^:]*|"
        r"put/?call|buy/?sell|estimation curve|discount curve|floating rate curve|"
        r"delta[^:]*|gamma[^:]*|vega[^:]*|rho[^:]*|theta[^:]*|scenario date.*)$"
    )
    same_line_labels = re.compile(
        r"(?i)^(instrument|type|global id|deal id|trade id|strike(?: price)?|spot price|"
        r"commodity spot/forward price|forward price|volatility[^:]*|foreign rate|domestic rate|"
        r"risk free rate|nominal|notional|start date|maturity date|expiry date|delivery date|"
        r"value date|calculated value[^:]*|computed value[^:]*|value from murex[^:]*|"
        r"murex pnl[^:]*|computed pnl[^:]*|price/spot[^:]*|percentage difference[^:]*|"
        r"put/?call|buy/?sell|estimation curve|discount curve|floating rate curve|"
        r"delta[^:]*|gamma[^:]*|vega[^:]*|rho[^:]*|theta[^:]*|scenario date)\s+(.+)$"
    )

    def emit(label: str, value: str) -> None:
        nonlocal record_no
        label = _clean(label)
        value = _clean(value)
        if not value:
            return
        if label.lower() in {"instrument", "type"} and current_record:
            record_no += 1
        rows.append({
            "record_no": record_no,
            "field_name": label,
            "value": value,
            "role": _role(label),
            "source_system": _source_system(label),
        })
        current_record[label.lower()] = value

    i = 0
    while i < len(lines):
        line = lines[i]
        if line.lower().startswith("table "):
            i += 1
            continue
        if line.lower() in {"[x]", "[x"} and i + 1 < len(lines):
            candidate = lines[i + 1]
            if NUMBER_RE.search(candidate):
                emit("Calculated Value", candidate)
                i += 2
                continue
        # A line that is itself a whole label is a label line, never a
        # label-and-value line.  Without this, "Strike price" on its own line
        # matched the shorter `strike` alternative and the extractor recorded
        # the field "Strike" with the value "price" - a label fragment stored
        # as a number would be.
        same_line = None if labels.fullmatch(line) else same_line_labels.match(line)
        if same_line and not (
            same_line.group(2).startswith("(%")
            or same_line.group(2).lower().startswith("(for ")
            or same_line.group(2).startswith("[")
            or re.fullmatch(r"\([A-Z]{2,8}(?:/[A-Z]{2,8})?\)", same_line.group(2))
        ):
            emit(same_line.group(1), same_line.group(2))
            i += 1
            continue
        same = re.match(r"^(.+?)\s{2,}(.+)$", line)
        if same and labels.match(same.group(1)):
            emit(same.group(1), same.group(2))
            i += 1
            continue
        label_match = labels.match(line)
        if label_match:
            marker_index = next((j for j in range(i + 1, min(i + 5, len(lines))) if lines[j].lower() == "[x]"), None)
            if marker_index is not None:
                value_index = next((j for j in range(marker_index + 1, min(marker_index + 4, len(lines))) if NUMBER_RE.search(lines[j])), None)
                if value_index is not None:
                    emit("Calculated Value", lines[value_index])
                    i = value_index + 1
                    continue
            value = ""
            for lookahead in range(1, 6):
                if i + lookahead >= len(lines):
                    break
                candidate = lines[i + lookahead]
                if labels.match(candidate) or same_line_labels.match(candidate) or candidate.lower().startswith("table "):
                    break
                # PDF layouts often put a unit/date note and [x]/[y] marker
                # between the label and the actual numeric result.
                metadata_marker = (
                    candidate.startswith("[")
                    or candidate.lower().startswith("(for ")
                    or candidate.startswith("(%")
                    or "[x]" in candidate.lower()
                    or "[y]" in candidate.lower()
                    or "*100" in candidate.lower()
                )
                if len(candidate) <= 120 and (
                    (NUMBER_RE.search(candidate) and not metadata_marker)
                    or candidate.lower() in {"call", "put", "buy", "sell", "yes", "no"}
                    or re.search(r"(?i)\b(curve|basis|zero|vol(?:atility)?|jibar)\b", candidate)
                ):
                    value = candidate
                    break
            if value:
                emit(line, value)
                i += lookahead + 1
                continue
        i += 1
    return rows


def init_database(connection: sqlite3.Connection) -> None:
    connection.executescript(
        """
        PRAGMA foreign_keys = ON;
        CREATE TABLE IF NOT EXISTS documents (
            document_id INTEGER PRIMARY KEY,
            file_name TEXT NOT NULL,
            file_path TEXT NOT NULL,
            sha256 TEXT NOT NULL UNIQUE,
            page_count INTEGER NOT NULL,
            extracted_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS validation_tables (
            table_id INTEGER PRIMARY KEY,
            document_id INTEGER NOT NULL REFERENCES documents(document_id),
            table_caption TEXT NOT NULL,
            page_start INTEGER NOT NULL,
            page_end INTEGER NOT NULL,
            raw_text TEXT NOT NULL,
            parsed_json TEXT NOT NULL,
            UNIQUE(document_id, table_caption, page_start, page_end)
        );
        CREATE TABLE IF NOT EXISTS validation_values (
            value_id INTEGER PRIMARY KEY,
            table_id INTEGER NOT NULL REFERENCES validation_tables(table_id),
            record_no INTEGER NOT NULL,
            field_name TEXT NOT NULL,
            value TEXT NOT NULL,
            role TEXT NOT NULL,
            source_system TEXT NOT NULL
        );
        CREATE INDEX IF NOT EXISTS ix_values_field ON validation_values(field_name);
        CREATE INDEX IF NOT EXISTS ix_values_source ON validation_values(source_system);
        CREATE TABLE IF NOT EXISTS benchmark_cases (
            benchmark_case_id INTEGER PRIMARY KEY,
            model_key TEXT NOT NULL,
            validation_type TEXT NOT NULL,
            document_id INTEGER NOT NULL REFERENCES documents(document_id),
            source_table_id INTEGER NOT NULL REFERENCES validation_tables(table_id),
            record_no INTEGER NOT NULL,
            instrument TEXT,
            trade_id TEXT,
            valuation_date TEXT,
            inputs_json TEXT NOT NULL,
            murex_outputs_json TEXT NOT NULL,
            independent_outputs_json TEXT NOT NULL,
            other_outputs_json TEXT NOT NULL,
            comparison_json TEXT NOT NULL,
            notes TEXT,
            UNIQUE(model_key, source_table_id, record_no)
        );
        CREATE INDEX IF NOT EXISTS ix_benchmark_model ON benchmark_cases(model_key);
        CREATE INDEX IF NOT EXISTS ix_benchmark_trade ON benchmark_cases(trade_id);
        """
    )


def _json_fields(rows: Iterable[sqlite3.Row], role: str | None = None, source: str | None = None) -> dict[str, object]:
    result: dict[str, object] = {}
    for row in rows:
        if role and row["role"] != role:
            continue
        if source and row["source_system"] != source:
            continue
        key = re.sub(r"[^a-z0-9]+", "_", row["field_name"].lower()).strip("_")
        if not key:
            continue
        value: object = row["value"]
        if key in result:
            if not isinstance(result[key], list):
                result[key] = [result[key]]
            result[key].append(value)
        else:
            result[key] = value
    return result


def _case_type(caption: str) -> str:
    low = caption.lower()
    if "greek" in low or any(x in low for x in ("delta", "gamma", "vega", "theta", "rho")):
        return "risk_sensitivity"
    if "stress" in low or "parallel" in low or "scenario" in low:
        return "stressed_output"
    if "economic pnl" in low or "p&l" in low:
        return "economic_pnl"
    if "input" in low or "sample deal" in low:
        return "input_data"
    return "base_valuation"


def populate_benchmark_cases(connection: sqlite3.Connection) -> int:
    """Create the first benchmark layer for Black-Scholes and interest-rate data.

    This is intentionally a candidate layer.  It does not claim that every
    PDF table is a complete trade case; the source_table_id and raw_text remain
    the authority for review.
    """
    connection.row_factory = sqlite3.Row
    # Legacy candidates are retained for audit. The v2 position-aware importer
    # (benchmark_extract.py) owns executable-workflow evidence, not these rows.
    selected = connection.execute(
        """
        SELECT d.document_id, d.file_name, t.table_id, t.table_caption, t.raw_text
        FROM documents d JOIN validation_tables t USING(document_id)
        WHERE (
            d.file_name = '1. Black Scholes_Model.pdf'
            AND lower(t.table_caption) NOT LIKE '%executive summary%'
            AND lower(t.table_caption) NOT LIKE '%model version%'
            AND lower(t.table_caption) NOT LIKE '%input data%'
            AND lower(t.table_caption) NOT LIKE '%findings%'
            AND lower(t.table_caption) NOT LIKE '%recommendations%'
        ) OR (
            d.file_name = '2. Cash Flow Discount Model.pdf'
            AND (
                lower(t.table_caption) LIKE '%sample deal details%'
                OR lower(t.table_caption) LIKE '%valuation results%'
                OR lower(t.table_caption) LIKE '%ir parallel results%'
                OR lower(t.table_caption) LIKE '%ir reset results%'
            )
        )
        ORDER BY d.file_name, t.page_start
        """
    ).fetchall()
    inserted = 0
    for table in selected:
        model_key = "black_scholes" if table["file_name"] == "1. Black Scholes_Model.pdf" else "interest_rate_swap"
        rows = connection.execute(
            "SELECT record_no, field_name, value, role, source_system FROM validation_values WHERE table_id=? ORDER BY value_id",
            (table["table_id"],),
        ).fetchall()
        if not rows:
            # A raw table can still be reviewed, but it is not a usable benchmark
            # case until at least one field has been parsed.
            continue
        record_numbers = sorted({row["record_no"] for row in rows})
        for record_no in record_numbers:
            record_rows = [row for row in rows if row["record_no"] == record_no]
            inputs = _json_fields(record_rows, role="input")
            murex = _json_fields(record_rows, role="output", source="Murex")
            independent = _json_fields(record_rows, role="output", source="Independent calculation")
            other = _json_fields(record_rows, role="output")
            for key in list(murex) + list(independent):
                other.pop(key, None)
            instrument = next((row["value"] for row in record_rows if row["field_name"].lower() in {"instrument", "type"}), None)
            trade_id = next((row["value"] for row in record_rows if "id" in row["field_name"].lower()), None)
            connection.execute(
                """
                INSERT INTO benchmark_cases(
                    model_key, validation_type, document_id, source_table_id, record_no,
                    instrument, trade_id, inputs_json, murex_outputs_json,
                    independent_outputs_json, other_outputs_json, comparison_json, notes
                ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)
                ON CONFLICT(model_key, source_table_id, record_no) DO NOTHING
                """,
                (
                    model_key, _case_type(table["table_caption"]), table["document_id"], table["table_id"], record_no,
                    instrument, trade_id, json.dumps(inputs, ensure_ascii=False),
                    json.dumps(murex, ensure_ascii=False), json.dumps(independent, ensure_ascii=False),
                    json.dumps(other, ensure_ascii=False), json.dumps({}, ensure_ascii=False),
                    "Candidate benchmark case; review raw_text before production comparison.",
                ),
            )
            inserted += 1
    connection.commit()
    return inserted


def extract(pdf_dir: Path, database: Path) -> dict[str, int]:
    pdfs = sorted(pdf_dir.glob("*.pdf"))
    database.parent.mkdir(parents=True, exist_ok=True)
    connection = sqlite3.connect(database)
    init_database(connection)
    documents = tables = values = 0
    now = datetime.now(timezone.utc).isoformat()
    try:
        for pdf in pdfs:
            digest = hashlib.sha256(pdf.read_bytes()).hexdigest()
            pages = read_pages(pdf)
            cursor = connection.execute(
                "INSERT OR IGNORE INTO documents(file_name,file_path,sha256,page_count,extracted_at) VALUES(?,?,?,?,?)",
                (pdf.name, str(pdf), digest, len(pages), now),
            )
            document_id = cursor.lastrowid or connection.execute("SELECT document_id FROM documents WHERE sha256=?", (digest,)).fetchone()[0]
            for isolated in isolate_tables(pages):
                parsed = parse_values(isolated)
                cursor = connection.execute(
                    "INSERT OR IGNORE INTO validation_tables(document_id,table_caption,page_start,page_end,raw_text,parsed_json) VALUES(?,?,?,?,?,?)",
                    (document_id, isolated.caption, isolated.page_start, isolated.page_end, isolated.text, json.dumps(parsed, ensure_ascii=False)),
                )
                table_id = connection.execute("SELECT table_id FROM validation_tables WHERE document_id=? AND table_caption=? AND page_start=? AND page_end=?", (document_id, isolated.caption, isolated.page_start, isolated.page_end)).fetchone()[0]
                already_parsed = connection.execute("SELECT 1 FROM validation_values WHERE table_id=? LIMIT 1", (table_id,)).fetchone()
                if not already_parsed:
                    for row in parsed:
                        connection.execute("INSERT INTO validation_values(table_id,record_no,field_name,value,role,source_system) VALUES(?,?,?,?,?,?)", (table_id, row["record_no"], row["field_name"], row["value"], row["role"], row["source_system"]))
                        values += 1
                tables += 1
            documents += 1
            connection.commit()
        populate_benchmark_cases(connection)
    finally:
        connection.close()
    return {"documents": documents, "tables": tables, "values": values}


def list_tables(database: Path) -> None:
    with sqlite3.connect(database) as db:
        for row in db.execute("SELECT d.file_name, t.table_caption, t.page_start, t.page_end, COUNT(v.value_id) FROM validation_tables t JOIN documents d USING(document_id) LEFT JOIN validation_values v USING(table_id) GROUP BY t.table_id ORDER BY d.file_name, t.page_start"):
            print(f"{row[0]} | p.{row[2]}-{row[3]} | {row[1]} | parsed values: {row[4]}")


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    extract_parser = sub.add_parser("extract")
    extract_parser.add_argument("--pdf-dir", type=Path, required=True)
    extract_parser.add_argument("--database", type=Path, required=True)
    list_parser = sub.add_parser("list")
    list_parser.add_argument("--database", type=Path, required=True)
    args = parser.parse_args(argv)
    if args.command == "extract":
        print(json.dumps(extract(args.pdf_dir, args.database), indent=2))
    else:
        list_tables(args.database)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
