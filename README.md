# JCR impact factor lookup for DOIs

Stdlib-only Python 3 tool (no dependencies). For each DOI it reports the journal's
JCR impact factor, rank, percentile, quartile and decile in every Web of Science category
present in your downloaded JCR exports.

## Data

JCR category exports from Web of Science (CSV), saved as `<data>/<JCR year>/*.csv`.
Filenames are arbitrary; a category may be split over several files (WoS export limit).
By default `<data>` is `../data`, the `data` folder next to this repo; override it with `--data`.

### Downloading the data

1. Go to Clarivate's Journal Citation Reports (<https://jcr.clarivate.com>) and log in
   (an institutional account is needed for exports).
2. Browse by category, select **one** category and list all its journals
   (keep the JCR year you want and all editions: SCIE, SSCI, AHCI, ESCI).
3. Export the journal list to **CSV**. One export holds at most 600 rows; split larger
   categories into several exports, as the tool pools and de-duplicates them.
4. Save the file as `<data>/<JCR year>/<any name>.csv` (e.g. `data/2025/JCR_Neurosciences.csv`).
5. Repeat for every category you need, then run `python3 jif_lookup.py pool`.

**Export one category at a time.** If several categories are selected at once, WoS exports
only the journal's aggregated JIF and quartile instead of one row per category, so the
per-category ranks, percentiles and deciles cannot be computed.

```
WoS/
├── code/            <- this repo
│   ├── jif_lookup.py
│   └── test_jif_lookup.py
└── data/
    ├── 2025/JCR_*.csv
    └── jcr_pooled.csv   (generated)
```

## Usage

```bash
# 1. pool all exports -> <data>/jcr_pooled.csv
#    (done automatically on the first lookup if the file is missing;
#     re-run after adding/changing exports - lookup only warns when the pool is stale)
python3 jif_lookup.py pool

# 2. DOI(s) inline, printed as a table (`lookup` is the default command)
python3 jif_lookup.py 10.1093/braincomms/fcag344
python3 jif_lookup.py https://doi.org/10.1093/braincomms/fcag344

# 3. CSV of DOIs -> CSV of results
python3 jif_lookup.py -i dois.csv -o results.csv [-c "DOI column"]

# options
python3 jif_lookup.py -i dois.csv -o out.csv --best   # one row per DOI: best category
python3 jif_lookup.py -i dois.csv -o out.csv --bib    # + authors, volume, issue, pages, citation...
python3 jif_lookup.py --data /path/to/data ...        # other data folder
```

**Input:** bare DOIs, `doi:10.…`, doi.org / dx.doi.org links (query strings and `#fragments`
ignored) and publisher URLs that contain the DOI (e.g. `…/doi/full/10.1002/…`).
In a CSV the tool uses the column given by `-c`, else the first column whose name contains
"doi", else the first column.

**Output:** one row per DOI × JCR category the journal is listed in:
`input, doi, article_title, journal_crossref, issn_crossref, pub_year, jcr_year_used,
year_note, journal_jcr, category, edition, jif, rank, n_in_category, percentile, quartile,
decile, status`, where `status` is `ok`, `journal_not_in_data`, `doi_not_found`,
`invalid_doi` or `lookup_error`.

- `--best` / `-b`: exactly one row per input item, the category with the highest percentile
  (ties: first alphabetically), plus `n_categories_matched`.
- `--bib`: adds `authors` (`Family, Given; …`), `n_authors`, `first_author`, `volume`, `issue`,
  `pages`, `article_number`, `published_date`, `publisher`, `type`, `url` and a formatted
  `citation`. In table mode the citations are printed above the table.

## Method

- Article metadata (journal ISSNs, publication year, bibliography) come from the Crossref API.
  Journals are matched by ISSN/eISSN, falling back to the journal title.
- JCR year: the publication year if `<data>/<year>` exists, otherwise the most recent year
  available (`year_note` = `exact` / `latest_available`).
- The WoS export has no rank, percentile or decile, so they are computed per category
  (editions SCIE/SSCI/ESCI ranked together, ties share the best rank):
  rank R = 1 + #journals with a higher JIF, N = journals with a JIF,
  percentile = (N − R + 0.5)/N·100 (the JCR JIF percentile), quartile = ⌈4R/N⌉,
  decile = ⌈10R/N⌉. This reproduces every JCR quartile in the 2025 exports.
  `<0.1` JIFs are ranked as 0.05.

## Tests

```bash
python3 -m unittest      # from the repo root (offline; one test reads the real exports)
```
