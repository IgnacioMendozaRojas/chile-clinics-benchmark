"""Superintendencia de Salud probe (development aid): which statistics can be downloaded, and how they look.

Reads the Superintendencia's publication pages, keeps the spreadsheet links whose title or
file name matches a pattern, downloads them to a temporary directory and reports, for each,
the sheets and the first rows of each sheet. Nothing is written to the repository.

    python -m clinics.sis_probe --annotate
    python -m clinics.sis_probe --pattern "(?i)irci|prestaciones" --max-files 4
"""

from __future__ import annotations

import argparse
import html
import io
import re
import sys
import urllib.parse

import pandas as pd
import requests

PAGES = {
    "methods": "https://www.superdesalud.gob.cl/tax-biblioteca-digital/publicaciones-6509/documentos-metodologicos-7455/",
    "topics": "https://www.superdesalud.gob.cl/tax-biblioteca-digital/estadisticas-3724/estadisticas-por-tema-3741/",
    "series": "https://www.superdesalud.gob.cl/tax-biblioteca-digital/estadisticas-3724/series-estadisticas-3757",
}
DEFAULT_PATTERN = (
    r"(?i)irci|prestaciones|suscripciones|desahucios|financier|cartera|planes-de-salud|series-estadisticas"
)
HEADERS = {"User-Agent": "Mozilla/5.0 (chile-clinics-benchmark probe)"}
CHUNK = 3000
MAX_NOTICES = 9


def links(page: str, session: requests.Session) -> list[str]:
    r = session.get(page, timeout=60)
    r.raise_for_status()
    hrefs = re.findall(r'href="([^"]+\.xlsx?)"', r.text, flags=re.I)
    seen, out = set(), []
    for h in hrefs:
        url = urllib.parse.urljoin(page, html.unescape(h))
        if url not in seen:
            seen.add(url)
            out.append(url)
    return out


def describe(content: bytes, url: str, rows: int = 6) -> list[str]:
    engine = "xlrd" if url.lower().endswith(".xls") else "openpyxl"
    sheets = pd.read_excel(io.BytesIO(content), sheet_name=None, header=None, nrows=40, engine=engine)
    out = [f"{len(sheets)} sheets"]
    for name, df in list(sheets.items())[:12]:
        df = df.dropna(how="all").dropna(axis=1, how="all")
        head = " | ".join(
            " ; ".join(str(v)[:40] for v in row if pd.notna(v)) for row in df.head(rows).itertuples(index=False)
        )
        out.append(f"[{name}] {df.shape[0]}x{df.shape[1]}: {head[:600]}")
    return out


def dump(content: bytes, url: str, directory: str) -> None:
    from pathlib import Path

    engine = "xlrd" if url.lower().endswith(".xls") else "openpyxl"
    stem = url.rsplit("/", 1)[-1].rsplit(".", 1)[0]
    out = Path(directory) / stem
    out.mkdir(parents=True, exist_ok=True)
    sheets = pd.read_excel(io.BytesIO(content), sheet_name=None, header=None, nrows=400, engine=engine)
    for i, (name, df) in enumerate(sheets.items()):
        df.dropna(how="all").dropna(axis=1, how="all").to_csv(
            out / f"{i:02d}_{re.sub(r'[^A-Za-z0-9]+', '_', str(name))}.csv"
        )


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--pattern", default=DEFAULT_PATTERN, help="regular expression on the file URL")
    p.add_argument("--max-files", type=int, default=8, help="newest matching files to download")
    p.add_argument("--annotate", action="store_true", help="also emit GitHub Actions notices")
    p.add_argument("--dump", help="directory: also write every sheet (first 400 rows) as CSV, for inspection")
    args = p.parse_args(argv)

    pattern = re.compile(args.pattern)
    session = requests.Session()
    session.headers.update(HEADERS)
    report: list[tuple[str, list[str]]] = []
    candidates = []
    for key, page in PAGES.items():
        try:
            found = links(page, session)
        except requests.RequestException as e:
            report.append((f"page {key}", [f"ERROR {e}"]))
            continue
        matching = [u for u in found if pattern.search(u)]
        report.append((f"page {key}", [f"{len(found)} spreadsheet links, {len(matching)} matching"] + matching[:40]))
        candidates += matching
    seen = set()
    for url in [u for u in candidates if not (u in seen or seen.add(u))][: args.max_files]:
        name = url.rsplit("/", 1)[-1]
        try:
            r = session.get(url, timeout=120)
            r.raise_for_status()
            report.append((name, [f"{len(r.content) / 1e3:.0f} KB {url}"] + describe(r.content, url)))
            if args.dump:
                dump(r.content, url, args.dump)
        except Exception as e:  # noqa: BLE001 - a probe reports every failure and goes on
            report.append((name, [f"ERROR {type(e).__name__}: {e}"]))

    notices = []
    for title, lines in report:
        print(f"## {title}")
        print("\n".join(lines))
        chunks, cur = [], ""
        for line in lines:
            if len(cur) + len(line) + 3 > CHUNK:
                chunks.append(cur)
                cur = ""
            cur += ("%0A" if cur else "") + line.replace("\n", " ")
        chunks.append(cur)
        notices += [(title, i + 1, len(chunks), c) for i, c in enumerate(chunks)]
    if args.annotate:
        for title, i, n, body in notices[:MAX_NOTICES]:
            print(f"::notice title={title[:60]} {i}/{n}::{body}", file=sys.stderr)
        if len(notices) > MAX_NOTICES:
            rest = "; ".join(t for t, *_ in notices[MAX_NOTICES:])
            print(f"::warning title=More results::{rest[:CHUNK]}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
