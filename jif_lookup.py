#!/usr/bin/env python3
"""Look up JCR impact factor, percentile, quartile and decile for DOIs.

Data: Web of Science / JCR category exports stored as data/<year>/*.csv
(one category per file, arbitrary filenames).

Subcommands
  pool    pool all exports into one CSV with computed rank/percentile/decile
  lookup  resolve DOIs via Crossref and report JCR metrics for every category

Stdlib only.
"""
from __future__ import annotations

import argparse
import csv
import json
import math
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from collections import defaultdict
from pathlib import Path

# Default data folder: ../data next to this repo (override with --data)
DEFAULT_DATA = Path(__file__).resolve().parent.parent / "data"
POOLED_NAME = "jcr_pooled.csv"

POOLED_FIELDS = [
    "jcr_year", "journal", "abbreviation", "publisher", "issn", "eissn",
    "category", "edition", "total_citations", "jif", "jif_raw", "jci",
    "n_in_category", "rank", "percentile", "quartile", "quartile_calc",
    "decile", "source_file",
]

# Extra bibliographic columns (--bib), inserted after article_title
BIB_FIELDS = [
    "authors", "n_authors", "first_author", "volume", "issue", "pages",
    "article_number", "published_date", "publisher", "type", "url", "citation",
]

OUTPUT_FIELDS = [
    "input", "doi", "article_title", "journal_crossref", "issn_crossref",
    "pub_year", "jcr_year_used", "year_note", "journal_jcr", "category",
    "edition", "jif", "rank", "n_in_category", "percentile", "quartile",
    "decile", "status",
]

USER_AGENT = "jif-lookup/0.1 (python-urllib)"
CROSSREF_URL = "https://api.crossref.org/works/"


# ---------------------------------------------------------------- parsing ---

def _na(s: str) -> str:
    s = (s or "").strip()
    return "" if s.upper() in ("N/A", "NA", "") else s


def parse_jif(raw: str) -> float | None:
    """'5.8' -> 5.8, '<0.1' -> 0.05, 'N/A' -> None."""
    raw = _na(raw).replace(",", "")
    if not raw:
        return None
    if raw.startswith("<"):
        try:
            return float(raw[1:]) / 2
        except ValueError:
            return None
    try:
        return float(raw)
    except ValueError:
        return None


def parse_export(path: Path, jcr_year: int) -> list[dict]:
    """Parse one JCR export file into a list of row dicts."""
    text = path.read_text(encoding="utf-8", errors="replace").replace("\x00", "")
    lines = text.splitlines()
    m = re.search(r"Selected JCR Year:\s*(\d{4})", lines[0] if lines else "")
    if m and int(m.group(1)) != jcr_year:
        print(f"warning: {path} header says JCR year {m.group(1)}, folder says {jcr_year}",
              file=sys.stderr)
    try:
        start = next(i for i, l in enumerate(lines) if l.startswith("Journal name"))
    except StopIteration:
        print(f"warning: no header row in {path}, skipped", file=sys.stderr)
        return []
    reader = csv.reader(lines[start:])
    header = [h.strip() for h in next(reader)]
    idx = {h: i for i, h in enumerate(header)}
    jif_col = next((h for h in header if h.endswith(" JIF")), None)
    jci_col = next((h for h in header if h.endswith(" JCI")), None)
    rows = []
    for r in reader:
        if len(r) < 10:
            continue  # blank / copyright / terms lines
        get = lambda h: r[idx[h]].strip() if h in idx and idx[h] < len(r) else ""
        jif_raw = get(jif_col) if jif_col else ""
        rows.append({
            "jcr_year": jcr_year,
            "journal": get("Journal name"),
            "abbreviation": get("JCR Abbreviation"),
            "publisher": get("Publisher"),
            "issn": _na(get("ISSN")).upper(),
            "eissn": _na(get("eISSN")).upper(),
            "category": get("Category"),
            "edition": get("Edition"),
            "total_citations": _na(get("Total Citations")).replace(",", ""),
            "jif": parse_jif(jif_raw),
            "jif_raw": jif_raw,
            "jci": _na(get(jci_col)) if jci_col else "",
            "quartile": _na(get("JIF Quartile")),
            "source_file": str(path.relative_to(path.parent.parent)),
        })
    return rows


def compute_ranks(rows: list[dict]) -> int:
    """Add rank/percentile/decile per (jcr_year, category). Returns #quartile mismatches.

    Rank = 1 + number of journals with strictly higher JIF (ties share best rank).
    Quartile = ceil(4R/N), decile = ceil(10R/N), percentile = (N - R + 0.5)/N*100.
    This reproduces the JCR quartiles in the exports exactly.
    """
    groups = defaultdict(list)
    for r in rows:
        groups[(r["jcr_year"], r["category"])].append(r)
    mismatches = 0
    for (year, cat), grp in groups.items():
        jifs = sorted((r["jif"] for r in grp if r["jif"] is not None), reverse=True)
        n = len(jifs)
        for r in grp:
            r["n_in_category"] = n
            if r["jif"] is None or n == 0:
                r.update(rank="", percentile="", quartile_calc="", decile="")
                continue
            rank = 1 + sum(1 for j in jifs if j > r["jif"])
            r["rank"] = rank
            r["percentile"] = round((n - rank + 0.5) / n * 100, 2)
            r["quartile_calc"] = f"Q{max(1, math.ceil(4 * rank / n))}"
            r["decile"] = f"D{max(1, math.ceil(10 * rank / n))}"
            if r["quartile"] and r["quartile"] != r["quartile_calc"]:
                mismatches += 1
                print(f"warning: quartile mismatch {year} {cat} {r['journal']}: "
                      f"JCR {r['quartile']} vs computed {r['quartile_calc']}", file=sys.stderr)
            if not r["quartile"]:
                r["quartile"] = r["quartile_calc"]
    return mismatches


def export_files(data_dir: Path) -> list[tuple[int, Path]]:
    out = []
    for ydir in sorted(data_dir.iterdir()):
        if ydir.is_dir() and re.fullmatch(r"\d{4}", ydir.name):
            out += [(int(ydir.name), f) for f in sorted(ydir.glob("*.csv"))]
    return out


def pool(data_dir: Path, out: Path, verbose: bool = True) -> list[dict]:
    rows, seen = [], set()
    files = export_files(data_dir)
    for year, f in files:
        for r in parse_export(f, year):
            key = (r["jcr_year"], r["category"], r["journal"].casefold(), r["issn"], r["eissn"])
            if key in seen:
                continue  # overlapping split exports
            seen.add(key)
            rows.append(r)
    mism = compute_ranks(rows)
    rows.sort(key=lambda r: (r["jcr_year"], r["category"],
                             r["rank"] if r["rank"] != "" else 10**9))
    out.parent.mkdir(parents=True, exist_ok=True)
    with out.open("w", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, fieldnames=POOLED_FIELDS, extrasaction="ignore")
        w.writeheader()
        for r in rows:
            w.writerow({**r, "jif": "" if r["jif"] is None else r["jif"]})
    if verbose:
        cats = {(r["jcr_year"], r["category"]) for r in rows}
        print(f"pooled {len(rows)} rows, {len(cats)} year/category pairs from "
              f"{len(files)} files -> {out} (quartile mismatches: {mism})", file=sys.stderr)
    return rows


def load_pooled(data_dir: Path, pooled: Path) -> list[dict]:
    """Read the pooled CSV; pool the exports first if it does not exist yet."""
    if not pooled.exists():
        print(f"pooled data {pooled} not found - pooling exports first", file=sys.stderr)
        if not pool(data_dir, pooled):
            sys.exit(f"pooling produced no rows - no JCR exports under {data_dir}/<year>/?")
    newer = [f for _, f in export_files(data_dir) if f.stat().st_mtime > pooled.stat().st_mtime]
    if newer:
        print(f"warning: {len(newer)} export file(s) are newer than {pooled.name} "
              f"(e.g. {newer[0]}); re-run `pool` to include them", file=sys.stderr)
    with pooled.open(encoding="utf-8") as fh:
        rows = list(csv.DictReader(fh))
    for r in rows:
        r["jcr_year"] = int(r["jcr_year"])
    return rows


# ------------------------------------------------------------------- DOIs ---

DOI_RE = re.compile(r"10\.\d{4,9}/\S+", re.IGNORECASE)
# trailing path parts publisher landing pages add after the DOI
PUBLISHER_SUFFIX_RE = re.compile(r"/(full|abstract|pdf|epdf|pdfdirect|html|fulltext)/?$",
                                 re.IGNORECASE)


def extract_doi(s: str) -> str | None:
    """DOI from a bare DOI, `doi:` prefix, doi.org link or publisher URL containing a DOI."""
    s = (s or "").strip().strip("<>\"'")
    if re.match(r"(https?://|www\.|(dx\.)?doi\.org/)", s, re.IGNORECASE):
        parts = urllib.parse.urlsplit(s if "://" in s else "https://" + s)
        s = parts.path  # drop ?query and #fragment
        if not parts.netloc.lower().endswith("doi.org"):
            s = PUBLISHER_SUFFIX_RE.sub("", s)
    s = urllib.parse.unquote(s)
    m = DOI_RE.search(s)
    if not m:
        return None
    return m.group(0).rstrip(".,;:)]}>\"'").lower()


def read_input_csv(path: Path, column: str | None) -> list[str]:
    with path.open(encoding="utf-8-sig", errors="replace", newline="") as fh:
        sample = fh.read(4096)
        fh.seek(0)
        try:
            dialect = csv.Sniffer().sniff(sample, delimiters=",;\t")
        except csv.Error:
            dialect = csv.excel
        rows = list(csv.reader(fh, dialect))
    if not rows:
        return []
    header = [h.strip() for h in rows[0]]
    if column:
        if column not in header:
            sys.exit(f"column {column!r} not in {path} (columns: {header})")
        ci, body = header.index(column), rows[1:]
    else:
        ci = next((i for i, h in enumerate(header) if "doi" in h.lower()), None)
        if ci is not None:
            body = rows[1:]
        else:  # no recognisable header: first column; keep first row if it is a DOI
            ci = 0
            body = rows if extract_doi(rows[0][0] if rows[0] else "") else rows[1:]
    return [r[ci].strip() for r in body if len(r) > ci and r[ci].strip()]


# --------------------------------------------------------------- Crossref ---

def fetch_crossref(doi: str, retries: int = 3) -> dict | None:
    url = CROSSREF_URL + urllib.parse.quote(doi, safe="/")
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    for attempt in range(retries):
        try:
            with urllib.request.urlopen(req, timeout=30) as resp:
                return json.load(resp).get("message")
        except urllib.error.HTTPError as e:
            if e.code == 404:
                return None
            if e.code in (429, 500, 502, 503, 504) and attempt < retries - 1:
                time.sleep(2 ** attempt * 2)
                continue
            raise
        except urllib.error.URLError:
            if attempt < retries - 1:
                time.sleep(2 ** attempt * 2)
                continue
            raise
    return None


def _year(msg: dict) -> int | None:
    for key in ("published-print", "published-online", "issued", "published"):
        parts = (msg.get(key) or {}).get("date-parts") or []
        if parts and parts[0] and parts[0][0]:
            return int(parts[0][0])
    return None


def crossref_meta(msg: dict) -> dict:
    issns = {i.upper() for i in msg.get("ISSN", [])}
    issns |= {d.get("value", "").upper() for d in msg.get("issn-type", [])}
    issns.discard("")
    first = lambda k: (msg.get(k) or [""])[0]
    return {
        "title": first("title"),
        "journal": first("container-title"),
        "short_journal": first("short-container-title"),
        "issns": sorted(issns),
        "year": _year(msg),
    }


def _date(msg: dict) -> str:
    for key in ("published-print", "published-online", "issued", "published"):
        parts = (msg.get(key) or {}).get("date-parts") or []
        if parts and parts[0] and parts[0][0]:
            return "-".join(f"{p:02d}" if i else str(p) for i, p in enumerate(parts[0]))
    return ""


def _author_name(a: dict) -> str:
    if a.get("family"):
        return f"{a['family']}, {a['given']}" if a.get("given") else a["family"]
    return a.get("name", "")


def _initials(given: str) -> str:
    return "".join(p[0] + "." for p in re.split(r"[\s.\-]+", given or "") if p)


def bib_fields(msg: dict, meta: dict) -> dict:
    """Bibliographic details from a Crossref record (for --bib)."""
    authors = [a for a in msg.get("author", []) if _author_name(a)]
    names = [_author_name(a) for a in authors]
    short = [f"{a['family']} {_initials(a.get('given', ''))}".strip() if a.get("family")
             else a.get("name", "") for a in authors]
    vol, iss = msg.get("volume", ""), msg.get("issue", "")
    pages, artno = msg.get("page", ""), msg.get("article-number", "")
    cite_auth = ", ".join(short[:20]) + (" et al." if len(short) > 20 else "")
    cite = f"{cite_auth.rstrip('.')}. " if cite_auth else ""
    cite += f"{meta['title'].rstrip('.')}. " if meta["title"] else ""
    cite += meta["journal"] or ""
    if meta["year"]:
        cite += f". {meta['year']}"
    if vol:
        cite += f";{vol}" + (f"({iss})" if iss else "")
    if pages or artno:
        cite += f":{pages or artno}"
    cite += f". doi:{msg.get('DOI', '').lower()}"
    return {
        "authors": "; ".join(names),
        "n_authors": len(names),
        "first_author": names[0] if names else "",
        "volume": vol, "issue": iss, "pages": pages, "article_number": artno,
        "published_date": _date(msg),
        "publisher": msg.get("publisher", ""),
        "type": msg.get("type", ""),
        "url": msg.get("URL", ""),
        "citation": cite,
    }


# ---------------------------------------------------------------- matching ---

def norm_title(s: str) -> str:
    s = (s or "").casefold().replace("&", " and ")
    s = re.sub(r"^the\s+", "", s)
    return re.sub(r"[^a-z0-9]+", "", s)


class JcrIndex:
    def __init__(self, rows: list[dict]):
        self.years = sorted({r["jcr_year"] for r in rows})
        self.by_issn = defaultdict(list)
        self.by_title = defaultdict(list)
        for r in rows:
            for i in (r["issn"], r["eissn"]):
                if i:
                    self.by_issn[i].append(r)
            for t in (r["journal"], r["abbreviation"]):
                if t:
                    self.by_title[norm_title(t)].append(r)

    def pick_year(self, pub_year: int | None) -> tuple[int | None, str]:
        if not self.years:
            return None, "no_data"
        if pub_year in self.years:
            return pub_year, "exact"
        return self.years[-1], "latest_available"

    def match(self, meta: dict, year: int) -> list[dict]:
        hits = {}
        for i in meta["issns"]:
            for r in self.by_issn.get(i, []):
                hits[id(r)] = r
        if not hits:
            for t in (meta["journal"], meta["short_journal"]):
                for r in self.by_title.get(norm_title(t), []) if t else []:
                    hits[id(r)] = r
        rows = [r for r in hits.values() if r["jcr_year"] == year]
        # same journal+category may appear once per edition string; keep unique
        uniq = {}
        for r in rows:
            uniq.setdefault((r["category"], r["journal"]), r)
        return sorted(uniq.values(), key=lambda r: r["category"])


def lookup_one(raw: str, index: JcrIndex, cache: dict) -> list[dict]:
    base = {k: "" for k in OUTPUT_FIELDS + BIB_FIELDS}
    base["input"] = raw
    doi = extract_doi(raw)
    if not doi:
        return [{**base, "status": "invalid_doi"}]
    base["doi"] = doi
    if doi not in cache:
        try:
            cache[doi] = fetch_crossref(doi)
        except Exception as e:  # network errors etc.
            print(f"error: crossref lookup failed for {doi}: {e}", file=sys.stderr)
            return [{**base, "status": f"lookup_error: {e}"}]
        time.sleep(0.1)
    msg = cache[doi]
    if msg is None:
        return [{**base, "status": "doi_not_found"}]
    meta = crossref_meta(msg)
    year, note = index.pick_year(meta["year"])
    base.update(article_title=meta["title"], journal_crossref=meta["journal"],
                issn_crossref=";".join(meta["issns"]), pub_year=meta["year"] or "",
                jcr_year_used=year or "", year_note=note, **bib_fields(msg, meta))
    hits = index.match(meta, year) if year else []
    if not hits:
        return [{**base, "status": "journal_not_in_data"}]
    return [{**base, "journal_jcr": r["journal"], "category": r["category"],
             "edition": r["edition"], "jif": r["jif_raw"], "rank": r["rank"],
             "n_in_category": r["n_in_category"], "percentile": r["percentile"],
             "quartile": r["quartile"], "decile": r["decile"], "status": "ok"}
            for r in hits]


def print_table(rows: list[dict], bib: bool = False) -> None:
    cols = ["doi", "pub_year", "jcr_year_used", "journal_jcr", "category", "jif",
            "rank", "n_in_category", "percentile", "quartile", "decile", "status"]
    if bib:  # full citation per DOI above the table
        seen = set()
        for r in rows:
            if r["citation"] and r["doi"] not in seen:
                seen.add(r["doi"])
                print(r["citation"])
        print()
    data = [[str(r[c]) for c in cols] for r in rows]
    widths = [max(len(c), *(len(d[i]) for d in data)) for i, c in enumerate(cols)]
    print("  ".join(c.ljust(w) for c, w in zip(cols, widths)))
    for d in data:
        print("  ".join(v.ljust(w) for v, w in zip(d, widths)))


def best_row(rows: list[dict]) -> dict:
    """Pick the category with the highest percentile (ties: first alphabetically)."""
    ok = [r for r in rows if r["status"] == "ok" and r["percentile"] != ""]
    if not ok:
        return {**rows[0], "n_categories_matched": 0}
    best = max(ok, key=lambda r: float(r["percentile"]))  # max keeps first on ties
    return {**best, "n_categories_matched": len(ok)}


# --------------------------------------------------------------------- CLI ---

COMMANDS = ("pool", "lookup")


def main(argv=None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    # `lookup` is the default command: `jif_lookup.py <DOI>` == `jif_lookup.py lookup <DOI>`
    if not argv or argv[0] not in (*COMMANDS, "-h", "--help"):
        argv.insert(0, "lookup")

    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--data", type=Path, default=DEFAULT_DATA,
                        help="folder with <year>/ subfolders of JCR exports (default: %(default)s)")
    common.add_argument("--pooled", type=Path, default=None,
                        help=f"pooled CSV path (default: <data>/{POOLED_NAME})")
    ap = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="Without a command, `lookup` is assumed.")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("pool", parents=[common], help="pool all exports into one CSV")
    lp = sub.add_parser("lookup", parents=[common], help="look up DOIs (default command)")
    lp.add_argument("dois", nargs="*", help="DOI(s) or DOI links")
    lp.add_argument("-i", "--input", type=Path, help="CSV file with DOIs")
    lp.add_argument("-c", "--column", help="DOI column name in the input CSV")
    lp.add_argument("-o", "--output", type=Path, help="output CSV (default: stdout table)")
    lp.add_argument("-b", "--best", action="store_true",
                    help="keep only the best category (highest percentile) per input item")
    lp.add_argument("--bib", action="store_true",
                    help="add bibliographic details (authors, volume, issue, pages, citation, ...)")
    args = ap.parse_args(argv)
    if args.pooled is None:
        args.pooled = args.data / POOLED_NAME

    if args.cmd == "pool":
        pool(args.data, args.pooled)
        return 0

    inputs = list(args.dois)
    if args.input:
        inputs += read_input_csv(args.input, args.column)
    if not inputs:
        ap.error("give DOI(s) inline or --input CSV")

    index = JcrIndex(load_pooled(args.data, args.pooled))
    cache, results = {}, []
    for n, raw in enumerate(inputs, 1):
        if len(inputs) > 1:
            print(f"[{n}/{len(inputs)}] {raw}", file=sys.stderr)
        rows = lookup_one(raw, index, cache)
        results += [best_row(rows)] if args.best else rows

    fields = list(OUTPUT_FIELDS)
    if args.bib:
        i = fields.index("article_title") + 1
        fields[i:i] = BIB_FIELDS
    if args.best:
        fields.append("n_categories_matched")
    if args.output:
        with args.output.open("w", newline="", encoding="utf-8") as fh:
            w = csv.DictWriter(fh, fieldnames=fields, extrasaction="ignore")
            w.writeheader()
            w.writerows(results)
        ok = len({r["doi"] for r in results if r["status"] == "ok"})
        print(f"wrote {len(results)} rows ({ok}/{len(inputs)} DOIs matched) -> {args.output}",
              file=sys.stderr)
    else:
        print_table(results, bib=args.bib)
    return 0


if __name__ == "__main__":
    sys.exit(main())
