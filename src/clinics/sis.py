"""The payer side: Isapre members, what they pay, and how solvent their Isapres are.

Source: Superintendencia de Salud statistics (spreadsheets on superdesalud.gob.cl). The newest
file of each kind is found on the Superintendencia's publication pages, downloaded to memory
and read by its row labels, so a moved column does not shift a figure:

* annual series 1990-last year, beneficiaries chapter: members (cotizantes), dependants,
  contracts signed and terminated, agreed premium and taxable wage (pesos of December of the
  last year)
* annual series, health services chapter: amounts billed by providers and paid by Isapres,
  by type of service. Only the share paid by Isapres in each year is used: the peso amounts
  break level in 2021 and 2024 (+28% real in 2024, against +2.5% in price and +2.5% in
  quantity per member in the Superintendencia's own cost indices)
* monthly contracts signed and terminated, current year to date
* cost indices (IRCI), latest two years: price billed to Isapres, quantity per member and
  coverage (share of the bill paid by the Isapre), annual average change
* quarterly financial statistics, latest quarter against the same quarter a year earlier:
  per-Isapre ratios and the three legal standards (equity, liquidity, guarantee)

    python -m clinics.sis --out data/processed

Writes isapre_members.csv, isapre_copay.csv, isapre_costs.csv and isapre_financials.csv. On a
download or layout failure it writes nothing and exits 0 with a warning, so the CMF tables are
still published and the previous Superintendencia tables are kept.
"""

from __future__ import annotations

import argparse
import html
import io
import re
import sys
import urllib.parse
from pathlib import Path

import pandas as pd
import requests

PAGES = {
    "series": "https://www.superdesalud.gob.cl/tax-biblioteca-digital/estadisticas-3724/series-estadisticas-3757",
    "topics": "https://www.superdesalud.gob.cl/tax-biblioteca-digital/estadisticas-3724/estadisticas-por-tema-3741/",
    "methods": "https://www.superdesalud.gob.cl/tax-biblioteca-digital/publicaciones-6509/documentos-metodologicos-7455/",
}
# file kind: (page, file-name pattern; the year in the name picks the newest)
FILES = {
    "members_series": ("series", r"cartera-de-beneficiarios-anos-1990-(\d{4})"),
    "services_series": ("series", r"prestaciones-de-salud-anos-1990-(\d{4})"),
    "contracts_month": ("topics", r"suscripcion-y-desahucios-(\d{4})"),
    "financials": ("topics", r"estadistica-trimestral-de-informacion-financiera-([a-z]+-\d{4})"),
    "irci": ("methods", r"resultados-irci-(\d{4})"),
}
MONTHS = ["enero", "febrero", "marzo", "abril", "mayo", "junio", "julio", "agosto", "septiembre", "octubre",
          "noviembre", "diciembre"]  # fmt: skip
MONTHS_EN = ["January", "February", "March", "April", "May", "June", "July", "August", "September", "October",
             "November", "December"]  # fmt: skip
HEADERS = {"User-Agent": "Mozilla/5.0 (chile-clinics-benchmark; public statistics)"}
SERVICES = {
    # label in the series: short name
    "Atenciones médicas": "Medical consultations",
    "Exámenes de diagnóstico": "Diagnostic tests",
    "Procedimientos apoyo clínico/terapéuticos": "Clinical and therapeutic procedures",
    "Intervenciones quirúrgicas": "Surgery",
    "Otras prestaciones": "Other services",
    "N°  Prestaciones adicionales": "Additional services (outside the Fonasa schedule)",
    "Total prestaciones": "All services",
}
IRCI = {"IVUFI": "price_billed", "ICI": "quantity_billed", "ICO": "coverage", "IVUBI": "price_paid_by_isapre"}


class LayoutError(ValueError):
    """A spreadsheet is not laid out as expected."""


# ---- finding the files --------------------------------------------------------------


def find_files(session: requests.Session) -> dict[str, str]:
    pages = {k: session.get(u, timeout=60) for k, u in PAGES.items()}
    out = {}
    for kind, (page, pattern) in FILES.items():
        r = pages[page]
        r.raise_for_status()
        links = [
            urllib.parse.urljoin(PAGES[page], html.unescape(h)) for h in re.findall(r'href="([^"]+\.xlsx)"', r.text)
        ]
        hits = [(m.group(1), u) for u in links if (m := re.search(pattern, u))]
        if not hits:
            raise LayoutError(f"{kind}: no file matching {pattern} on {PAGES[page]}")
        out[kind] = max(hits, key=lambda h: _sort_key(h[0]))[1]
    return out


def _sort_key(tag: str):
    """'2025' or 'junio-2026' -> sortable (year, month)."""
    m = re.match(r"([a-z]+)-(\d{4})", tag)
    if m:
        return int(m.group(2)), MONTHS.index(m.group(1)) + 1 if m.group(1) in MONTHS else 0
    return int(tag), 13


def read_book(content: bytes) -> dict[str, pd.DataFrame]:
    return pd.read_excel(io.BytesIO(content), sheet_name=None, header=None, engine="openpyxl")


# ---- reading tables by their labels ---------------------------------------------------------


def _sheet(book: dict[str, pd.DataFrame], pattern: str) -> pd.DataFrame:
    for name, df in book.items():
        if re.search(pattern, re.sub(r"[\W_]+", " ", str(name)).strip(), flags=re.I):  # "Indic. Fin." = "Indic_Fin"
            return df.reset_index(drop=True)
    raise LayoutError(f"no sheet matching {pattern} among {list(book)[:20]}")


def _text(v) -> str:
    return re.sub(r"\s+", " ", str(v)).strip() if pd.notna(v) else ""


def _block(df: pd.DataFrame, title: str) -> pd.DataFrame:
    """Rows from the one whose text matches `title` to the next 'CUADRO' heading."""
    rows = [i for i in range(len(df)) if any(re.search(title, _text(v), flags=re.I) for v in df.iloc[i])]
    if not rows:
        raise LayoutError(f"no table titled {title}")
    start = rows[0]
    end = next(
        (i for i in range(start + 1, len(df)) if any(_text(v).upper().startswith("CUADRO") for v in df.iloc[i])),
        len(df),
    )
    return df.iloc[start:end].reset_index(drop=True)


def _year(v) -> int | None:
    m = re.match(r"^((?:19|20)\d{2})(?:\.0)?\b", _text(v))
    return int(m.group(1)) if m else None


def _by_year(block: pd.DataFrame, label: str) -> pd.Series:
    """Values of the row labelled `label` (exact text, first match) under the block's year header."""
    header = next((i for i in range(len(block)) if sum(_year(v) is not None for v in block.iloc[i]) >= 2), None)
    if header is None:
        raise LayoutError("no year header")
    years = {j: _year(v) for j, v in enumerate(block.iloc[header]) if _year(v) is not None}
    for i in range(header + 1, len(block)):
        labels = [_text(v) for v in block.iloc[i, : min(years)]]
        if _text(label) in labels:
            values = {y: pd.to_numeric(block.iat[i, j], errors="coerce") for j, y in years.items()}
            return pd.Series(values, dtype=float).sort_index()
    raise LayoutError(f"no row {label!r}")


# ---- the four tables -------------------------------------------------------------------------


def members(series_book: dict, month_book: dict | None) -> pd.DataFrame:
    stock = _sheet(series_book, r"cartera\W+anual")
    contracts = _sheet(series_book, r"suscripci.n\W+y\W+desahucios")
    premium = _sheet(series_book, r"cotizaci.n\W+pactada")
    wage = _sheet(series_book, r"renta\W+imponible\W+promedio")
    out = pd.DataFrame(
        {
            "members": _by_year(_block(stock, r"^COTIZANTES VIGENTES"), "Total Sistema"),
            "dependants": _by_year(_block(stock, r"^CARGAS VIGENTES"), "Total Sistema"),
            "contracts_signed": _by_year(_block(contracts, r"^SUSCRIPCIONES Y DESAHUCIOS"), "Suscripciones"),
            "contracts_terminated": _by_year(_block(contracts, r"^SUSCRIPCIONES Y DESAHUCIOS"), "Desahucios"),
            "terminated_by_member": _by_year(_block(contracts, r"DESAHUCIOS .*POR TIPO"), "Voluntarios"),
            "terminated_by_isapre": _by_year(_block(contracts, r"DESAHUCIOS .*POR TIPO"), "Por parte de la Isapre"),
            "premium_real": _by_year(
                _block(premium, r"^COTIZACI.N PACTADA PROMEDIO DEL SISTEMA ISAPRE$"), "Total Sistema"
            ),
            "taxable_wage_real": _by_year(_block(wage, r"^RENTA IMPONIBLE PROMEDIO"), "Total Sistema"),
        }
    )
    out.index.name = "year"
    out = out.dropna(how="all").reset_index()
    out["beneficiaries"] = out["members"] + out["dependants"]
    out["net_contracts"] = out["contracts_signed"] - out["contracts_terminated"]
    out["premium_to_wage"] = out["premium_real"] / out["taxable_wage_real"]
    out["period"] = out["year"].astype(int).astype(str)
    out["months"] = 12
    if month_book is not None:
        ytd = contracts_ytd(month_book)
        if ytd is not None and ytd["year"] > out["year"].max():
            out = pd.concat([out, pd.DataFrame([ytd])], ignore_index=True)
    return out


def contracts_ytd(month_book: dict) -> dict | None:
    """Current year to date from the monthly file: 'Total Sistema' of the TOTAL sheet."""
    total = _sheet(month_book, r"^total$|_total$")
    title = " ".join(_text(v) for v in total.iloc[:6].to_numpy().ravel())
    m = re.search(r"TOTAL ((?:19|20)\d{2})", title)
    if not m:
        raise LayoutError("monthly contracts: no year in the TOTAL sheet title")
    year = int(m.group(1))
    header = next(i for i in range(len(total)) if any("Contratos Suscritos" in _text(v) for v in total.iloc[i]))
    cols = {_text(v): j for j, v in enumerate(total.iloc[header])}
    row = next(i for i in range(header, len(total)) if "Total Sistema" in [_text(v) for v in total.iloc[i]])
    signed = next(j for k, j in cols.items() if "Contratos Suscritos" in k)
    terminated = next(j for k, j in cols.items() if k == "N° Total Desahucios")
    voluntary = next(j for k, j in cols.items() if "Desahucios Voluntarios" in k)
    by_isapre = next(j for k, j in cols.items() if "Total Desahucios por parte de la Isapre" in k)
    months = sum(
        1
        for name, df in month_book.items()
        if any(re.search(rf"(^|_){mo}$", str(name), flags=re.I) for mo in MONTHS) and _has_total(df)
    )
    g = lambda j: float(pd.to_numeric(total.iat[row, j], errors="coerce"))  # noqa: E731
    return {
        "year": year,
        "contracts_signed": g(signed),
        "contracts_terminated": g(terminated),
        "terminated_by_member": g(voluntary),
        "terminated_by_isapre": g(by_isapre),
        "net_contracts": g(signed) - g(terminated),
        "period": f"{year} to {MONTHS_EN[months - 1]}" if months else str(year),
        "months": months,
    }


def _has_total(df: pd.DataFrame) -> bool:
    """A monthly sheet with a 'Total Sistema' row carrying a positive count (empty months have none)."""
    for i in range(len(df)):
        if "Total Sistema" in [_text(v) for v in df.iloc[i]]:
            return bool((pd.to_numeric(df.iloc[i], errors="coerce") > 0).any())
    return False


def copay(services_book: dict) -> pd.DataFrame:
    """Share of the bill paid by the member, by type of service and year: 1 - billed / paid by the Isapre.

    Computed from the two amounts of the same year (units and price base cancel). The published
    percentage row is not used: for 2021 it disagrees with the amounts it is derived from.
    """
    sheet = _sheet(services_book, r"resumen\W+prestaciones")
    block = _block(sheet, r"N. DE PRESTACIONES OTORGADAS")
    header = next(i for i in range(len(block)) if sum(_year(v) is not None for v in block.iloc[i]) >= 2)

    def section(start: str, end: str) -> pd.DataFrame:
        first = [_text(v) for v in block.iloc[:, 0]]
        i = next(k for k, t in enumerate(first) if t.startswith(start))
        j = next(k for k, t in enumerate(first) if k > i and t.startswith(end))
        return pd.concat([block.iloc[[header]], block.iloc[i:j]], ignore_index=True)

    billed = section("Monto facturado", "Monto bonificado")
    paid = section("Monto bonificado", "Porcentaje de bonificaci")
    totals = {"Total prestaciones": ("Monto total facturado", "Monto total bonificado")}
    rows = []
    for label, name in SERVICES.items():
        b_label, p_label = totals.get(label, (label, label))
        try:
            share = 1 - _by_year(paid, p_label) / _by_year(billed, b_label)
        except LayoutError:
            if label in totals:
                raise
            continue  # a service type the file no longer lists
        rows += [{"year": y, "service": name, "paid_by_member": v} for y, v in share.dropna().items()]
    out = pd.DataFrame(rows)
    if out.empty or not out["paid_by_member"].between(0, 1).all():
        raise LayoutError("copay shares outside 0-1")
    return out


def costs(irci_books: dict[int, dict]) -> pd.DataFrame:
    """Annual average change of each cost index, one row per year and index."""
    rows = []
    for year, book in sorted(irci_books.items()):
        for sheet, name in IRCI.items():
            df = _sheet(book, rf"(^|_){sheet}$")
            header = next(i for i in range(len(df)) if any("Variación promedio" in _text(v) for v in df.iloc[i]))
            col = next(j for j, v in enumerate(df.iloc[header]) if "Variación promedio" in _text(v))
            values = pd.to_numeric(df.iloc[header + 1 :, col], errors="coerce").dropna()
            if values.empty:
                raise LayoutError(f"IRCI {year} {sheet}: no annual average change")
            rows.append({"year": year, "index": name, "source_index": sheet, "annual_change": values.iloc[-1] / 100})
    return pd.DataFrame(rows)


def financials(book: dict, as_of: str) -> pd.DataFrame:
    """Per-Isapre ratios and legal standards, same quarter this year and a year earlier."""
    specs = {
        r"indic\W+fin\W+comparados\W+isapre": [
            ("Liquidez", "liquidity"),
            ("Endeudamiento", "leverage"),
            ("Rentabilidad del Capital", "return_on_equity"),
            ("Rentabilidad del Ingreso", "return_on_revenue"),
            ("Siniestralidad", "loss_ratio"),
        ],
        r"est.ndares\W+legales\W+comparados": [
            ("Patrimonio", "standard_equity"),
            ("Liquidez", "standard_liquidity"),
            ("Garantía", "standard_guarantee"),
        ],
    }
    rows = []
    for pattern, measures in specs.items():
        df = _sheet(book, pattern)
        head = next(i for i in range(len(df)) if any(_text(v) == "Isapre" for v in df.iloc[i]))
        name_col = next(j for j, v in enumerate(df.iloc[head]) if _text(v) == "Isapre")
        years = df.iloc[head + 1]
        for label, measure in measures:
            col = next(j for j, v in enumerate(df.iloc[head]) if label.lower() in _text(v).lower())
            for j in (col, col + 1):
                year = _year(years.iat[j])
                for i in range(head + 2, len(df)):
                    isapre = _text(df.iat[i, name_col])
                    value = pd.to_numeric(df.iat[i, j], errors="coerce")
                    if isapre and pd.notna(value):
                        rows.append(
                            {"as_of": as_of, "year": year, "isapre": isapre, "measure": measure, "value": value}
                        )
    out = pd.DataFrame(rows)
    if out.empty or "Total Sistema" not in set(out["isapre"]):
        raise LayoutError("financials: no system total")
    return out


# ---- running it ---------------------------------------------------------------------------


def collect(session: requests.Session) -> dict[str, pd.DataFrame]:
    urls = find_files(session)
    get = lambda url: read_book(_download(session, url))  # noqa: E731
    irci_page = session.get(PAGES["methods"], timeout=60).text
    irci_years = sorted({int(y) for y in re.findall(r"resultados-irci-(\d{4})\.xlsx", irci_page)})[-2:]
    irci_books = {}
    for y in irci_years:
        url = next(u for u in re.findall(rf'href="([^"]+resultados-irci-{y}\.xlsx)"', irci_page))
        irci_books[y] = get(urllib.parse.urljoin(PAGES["methods"], html.unescape(url)))
    as_of = re.search(FILES["financials"][1], urls["financials"]).group(1)
    return {
        "isapre_members": members(get(urls["members_series"]), get(urls["contracts_month"])),
        "isapre_copay": copay(get(urls["services_series"])),
        "isapre_costs": costs(irci_books),
        "isapre_financials": financials(get(urls["financials"]), as_of),
    }


def _download(session: requests.Session, url: str) -> bytes:
    r = session.get(url, timeout=120)
    r.raise_for_status()
    return r.content


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--out", type=Path, default=Path("data/processed"))
    p.add_argument("--annotate", action="store_true", help="emit GitHub Actions annotations")
    args = p.parse_args(argv)
    session = requests.Session()
    session.headers.update(HEADERS)
    try:
        tables = collect(session)
    except (requests.RequestException, LayoutError, StopIteration, KeyError) as e:
        msg = f"Superintendencia tables not updated ({type(e).__name__}: {e}); previous tables kept"
        print(msg, file=sys.stderr)
        if args.annotate:
            print(f"::warning title=Superintendencia::{msg}", file=sys.stderr)
        return 0
    args.out.mkdir(parents=True, exist_ok=True)
    for name, df in tables.items():
        df.to_csv(args.out / f"{name}.csv", index=False, float_format="%.10g")
    m = tables["isapre_members"].iloc[-1]
    summary = f"members to {m['period']}, financials {tables['isapre_financials']['as_of'].iloc[0]}"
    print(summary)
    if args.annotate:
        print(f"::notice title=Superintendencia::{summary}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
