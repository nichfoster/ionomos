"""
Search engines as adapters: which engine made the results in a folder, how to load them, and what it
was run with (D36).

    found = detect(workdir)            # best Detected(engine, method, path, score) or None
    m, notes = load(found)             # QuantMatrix, for engines without a dedicated loader in quant.py
    prov = provenance(workdir, method) # {"engine", "version", "files", "quantity", "fdr", ...} for the report

Each adapter recognises its outputs by file name and header, with a confidence score, so a folder of
results from any supported engine can be analysed with `ionomos analyze <folder>`:

    FragPipe            isoDTB label quant, TMT-Integrator, DIA-NN inside FragPipe, IonQuant combined_protein
                        (loaded by quant.py / isodtb.py / tmt.py; detected in downstream.detect_method)
    DIA-NN (standalone) *pg_matrix.tsv (as FragPipe's DIA), or the long report: report.tsv (1.x) or
                        report.parquet (2.x, needs the optional pyarrow package)
    MaxQuant            combined/txt/proteinGroups.txt: LFQ intensity, else Intensity, or Reporter intensity
                        corrected (TMT); reverse / contaminant / only-by-site rows removed
    Spectronaut         a PG pivot report (<run>.PG.Quantity) or the long BGS report (R.FileName, R.Condition,
                        R.Replicate, PG.ProteinGroups, PG.Quantity)
    AlphaDIA            pg.matrix.tsv
    MSstats format      long ProteinName / PeptideSequence / PrecursorCharge / FragmentIon / ProductCharge /
                        IsotopeLabelType / Condition / BioReplicate / Run / Intensity (quantms, Skyline, and any
                        engine with an MSstats converter): proteins summarised by Tukey median polish
    MSstatsTMT format   long ProteinName / PeptideSequence / Charge / PSM / Mixture / TechRepMixture / Run / Channel /
                        Condition / BioReplicate / Intensity: summarised as MSstatsTMT's proteinSummarization
                        (MedianPolish), one sample per mixture and channel, plexes on the Norm channels' scale
    Proteome Discoverer a Proteins table exported as text (Abundance / Abundances (Normalized) columns)
    Sage                lfq.tsv (peptide ions x files): proteins by Occam's razor grouping and Tukey median
                        polish; peptide and protein q-values at 1%. TMT: tmt.tsv (reporter ions per spectrum)
                        joined to results.sage.tsv, summarised as the MSstatsTMT format is, one sample per plex
                        and channel
    any table           the fallback (anytable.py, D33)

Ionomos never runs or ships these engines here; it only reads what they wrote. Nothing is written into the
engine's folder.

Notes: one that only says what was read or done as planned (the quantity, the q-value filter, the summary, the
razor and fraction steps, gene names from the FASTA) is a quant.Info, kept out of the job's warnings (D110, D118);
one asking for the conditions of 'unassigned' channels is a quant.AsksConditions, dropped once the design gives
them (sdrfdesign.answered); every other note (a repaired or damaged table, a missing run, a setting not used) is a
plain str, a warning.
"""
from __future__ import annotations

import csv
import math
import re
from collections import defaultdict
from dataclasses import dataclass, field
from pathlib import Path

from ionomos.downstream import anytable
from ionomos.downstream import rollup as _rollup
from ionomos.downstream.quant import AsksConditions, Feature, Info, QuantMatrix, run_stem, sum_fractions
from ionomos.downstream.tables import num, open_text
from ionomos.downstream.tables import reader as text_rows  # an engine's own tab file, line by line

SKIP_DIRS = {"results", "ionomos_run", "__MACOSX", "fragpipe-analyst"}
LONG_FDR = 0.01  # precursor and protein-group q-value filter for long reports (the engines' own default)


@dataclass
class Detected:
    engine: str             # "DIA-NN", "MaxQuant", ... (shown in the report)
    method: str             # the key load_quantities() dispatches on
    path: Path              # the table to read
    score: float            # 0..1, how sure
    details: dict = field(default_factory=dict)


# ------------------------------------------------------------------ helpers --


def _files(root: Path, depth: int = 4):
    root = Path(root)
    if root.is_file():
        yield root
        return
    for p in sorted(root.rglob("*")):
        try:
            rel = p.relative_to(root).parts
        except ValueError:
            continue
        if len(rel) > depth or any(x in SKIP_DIRS or "_previous_" in x for x in rel[:-1]):
            continue
        if p.is_file():
            yield p


def _header(path: Path) -> list[str]:
    """First line of a text table, split on its delimiter as csv reads it (a quoted header may hold the delimiter:
    Proteome Discoverer's 'Abundance: F1: 126, Sample, DMSO' in a comma file); [] on failure. UTF-16 and cp1252
    files are read as tables.open_text reads them; an .xlsx (a report saved again from Excel) by its first row."""
    if Path(path).suffix.lower() == ".xlsx":
        return _xlsx_header(Path(path))
    try:
        with open_text(path) as fh:
            line = fh.readline(1 << 20)
    except OSError:
        return []
    delim = "\t" if line.count("\t") >= max(line.count(","), line.count(";")) else (
        "," if line.count(",") >= line.count(";") else ";")
    if "\t" in line and Path(path).suffix.lower() in (".tsv", ".txt", ".tab"):  # headers with commas (PD TMT)
        delim = "\t"
    cells = next(csv.reader([line.rstrip("\r\n")], delimiter=delim), [])
    return [h.strip().strip('"') for h in cells]


_XLSX_HEADERS: dict[tuple[str, int, int], list[str]] = {}


def _xlsx_header(path: Path) -> list[str]:
    """The first row of an .xlsx's first sheet (remembered per file, size and time: detection asks once per
    adapter); [] when it can't be read."""
    try:
        st = path.stat()
        key = (str(path), st.st_size, st.st_mtime_ns)
        if key not in _XLSX_HEADERS:
            if len(_XLSX_HEADERS) > 64:
                _XLSX_HEADERS.clear()
            rows = anytable._xlsx(path) if st.st_size <= anytable.SCAN_BYTES else []
            _XLSX_HEADERS[key] = [str(h).strip() for h in rows[0]] if rows else []
        return _XLSX_HEADERS[key]
    except (OSError, anytable.TableError, ValueError, KeyError, IndexError, SyntaxError):  # SyntaxError: bad XML
        return []


def _read_long(path: Path, want: list[str], notes: list[str] | None = None,
               need: tuple[str, ...] = ()) -> tuple[list[str], list[list[str]]]:
    """A long table (tsv/csv or parquet): only the wanted columns that exist, in that order. notes: a list for what
    the reader repaired (decimal commas or thousands separators, a cut-off last row, a stray quote: anytable.
    read_table). need: columns without which the table is not this engine's: TableError naming the missing ones.
    A column named twice is read from its first occurrence."""
    if path.suffix.lower() == ".parquet":
        try:
            import pyarrow.parquet as pq  # optional: DIA-NN 2.x / AlphaDIA parquet reports
        except ImportError as exc:
            raise anytable.TableError(
                f"{path.name} is a Parquet file; reading it needs the optional package pyarrow "
                "(pip install pyarrow), or re-run DIA-NN with --matrices to also get report.pg_matrix.tsv") from exc
        try:
            names = pq.ParquetFile(path).schema_arrow.names
            cols = [c for c in want if c in names]
            _need(path, cols, need)
            table = pq.read_table(path, columns=cols)
        except (OSError, ValueError) as exc:  # pyarrow.ArrowInvalid is a ValueError: not Parquet, or cut off
            if isinstance(exc, anytable.TableError):
                raise
            raise anytable.TableError(f"{path.name} can't be read as a Parquet file ({exc}); it may be damaged or "
                                      "still being written: copy or export it again") from exc
        data = [table.column(c).to_pylist() for c in cols]
        rows = [["" if v is None else str(v) for v in r] for r in zip(*data, strict=True)]
        return cols, rows
    header, rows = anytable.read_table(path, notes)
    idx = [header.index(c) for c in want if c in header]
    cols = [header[j] for j in idx]
    _need(path, cols, need)
    return cols, [[r[j] if j < len(r) else "" for j in idx] for r in rows]


def _need(path: Path, cols: list[str], need: tuple[str, ...]) -> None:
    missing = [c for c in need if c not in cols]
    if missing:
        raise anytable.TableError(f"{path.name} has no column {', '.join(missing)}, which this format needs "
                                  "(the header may be damaged, or the export left the column out)")


def _log2(v: float | None) -> float | None:
    return math.log2(v) if v is not None and v > 0 else None


def _matrix_from_long(path: Path, feats: dict[str, Feature], cells: dict[tuple[str, str], float],
                      runs: list[str], cond: dict[str, str], rep: dict[str, int], exp: str,
                      notes: list[str], meta: dict) -> QuantMatrix:
    """(feature id, run) -> linear quantity, as a QuantMatrix of log2 values (runs renamed to samples)."""
    from ionomos.downstream.doctor import suggest_conditions

    ids = list(feats)
    samples, colmap = [], {}
    for r in runs:
        base = r
        if r in cond and r in rep:
            base = f"{cond[r]}_{rep[r]}"
        s, k = base, 2
        while s in colmap:
            s, k = f"{base}.{k}", k + 1
        samples.append(s)
        colmap[s] = r
    if not cond:
        guessed = suggest_conditions(samples)
        cond_s = {s: guessed[s] for s in samples}
    else:
        cond_s = {s: cond.get(colmap[s], s) for s in samples}
    reps = {s: rep[colmap[s]] for s in samples if colmap[s] in rep}
    for s in samples:
        if s not in reps and s.rsplit("_", 1)[-1].isdecimal():
            reps[s] = int(s.rsplit("_", 1)[1])
    values = [[_log2(cells.get((i, colmap[s]))) for s in samples] for i in ids]
    if cond:
        meta = {**meta, "conditions_from": "engine"}
    return QuantMatrix("intensity", "protein", [feats[i] for i in ids], samples, values, cond_s, str(path),
                       notes=notes, exp=exp, replicate=reps, columns=colmap, meta=meta)


def _rolled_up(feats_of: dict[str, dict[str, dict[str, float]]], runs: list[str], method: str
               ) -> dict[tuple[str, str], float]:
    """protein -> feature -> run -> log2 quantity, rolled up per protein by `method` (rollup.py, D76) ->
    {(protein, run): linear quantity}."""
    cells: dict[tuple[str, str], float] = {}
    for prot, fmap in feats_of.items():
        summ = _rollup.summarise([[fmap[f].get(r) for r in runs] for f in fmap], method)
        for r, s in zip(runs, summ, strict=True):
            if s is not None:
                cells[(prot, r)] = 2.0 ** s
    return cells


def _split_note(feats_of: dict[str, dict[str, dict[str, float]]], runs: list[str], method: str) -> list[str]:
    """MaxLFQ: a note when proteins have samples in more than one group that share no feature (each group is
    scaled on its own, so values across the groups are not ratios), else []. A warning, so a note of its own after
    the loader's summary (an Info)."""
    if method != "maxlfq":
        return []
    split = sum(1 for fmap in feats_of.values()
                if len({c for c in _rollup.components([[fmap[f].get(r) for r in runs] for f in fmap])
                        if c is not None}) > 1)
    return [f"{split:,} protein(s) have samples that share no feature with the others (MaxLFQ scales each such "
            "group on its own)"] if split else []


class _QFilter:
    """The long reports' 1 % filter on their q-value columns (those of `names` the table has). A row passes when
    every such q-value is at most LONG_FDR. A row whose q-value cell is blank or not a number is left out too, and
    counted: nothing says it passed (a cut or damaged report). A column with no number in any row is not used as a
    filter at all, with a note, rather than leaving out every row."""

    def __init__(self, cols: list[str], rows: list[list[str]], names: tuple[str, ...]):
        present = [c for c in names if c in cols]
        self.blank_cols = [c for c in present if not any(num(r[cols.index(c)]) is not None for r in rows)]
        self.cols = [cols.index(c) for c in present if c not in self.blank_cols]
        self.dropped = 0
        self.no_value = 0

    def passes(self, r: list[str]) -> bool:
        for j in self.cols:
            q = num(r[j])
            if q is None:
                self.no_value += 1
                return False
            if q > LONG_FDR:
                self.dropped += 1
                return False
        return True

    def notes(self, name: str) -> list[str]:
        out = []
        if self.no_value:
            out.append(f"{name}: {self.no_value:,} row(s) with a blank or unreadable q-value were left out (nothing "
                       "says they pass the 1% filter)")
        if self.blank_cols:
            out.append(f"{name}: {', '.join(self.blank_cols)} holds no numbers, so it was not used as a filter")
        return out


# ------------------------------------------------------------------ DIA-NN --


def _diann_long_score(path: Path) -> float:
    if path.suffix.lower() == ".parquet":  # the name is the signal; the columns are checked when it is read
        return 0.9
    h = set(_header(path))
    need = {"Run", "Protein.Group", "Precursor.Id"}
    if not need <= h:
        return 0.0
    return 0.9 if ("PG.MaxLFQ" in h or "PG.Quantity" in h) else 0.5


def load_diann_long(path: Path, rollup: str = "auto") -> QuantMatrix:
    """DIA-NN's long report -> protein matrix: one PG.MaxLFQ per run and protein group, precursors at
    Q.Value <= 1% and protein groups at PG.Q.Value <= 1% (DIA-NN's matrices use the same 1%).

    rollup (analysis.rollup, D76): auto keeps DIA-NN's own PG.MaxLFQ; median_polish or maxlfq rolls the
    precursors (Precursor.Normalised, else Precursor.Quantity) up to the protein groups with Ionomos' own code."""
    want = ["Run", "Protein.Group", "Protein.Ids", "Genes", "Protein.Names", "First.Protein.Description",
            "PG.MaxLFQ", "PG.Quantity", "Q.Value", "PG.Q.Value", "Global.PG.Q.Value", "Precursor.Id",
            "Precursor.Normalised", "Precursor.Quantity"]
    read_notes: list[str] = []
    cols, rows = _read_long(path, want, read_notes)
    ix = {c: j for j, c in enumerate(cols)}
    qcol = "PG.MaxLFQ" if "PG.MaxLFQ" in ix else "PG.Quantity" if "PG.Quantity" in ix else None
    method = _rollup.resolve(rollup, "engine")
    pcol = next((c for c in ("Precursor.Normalised", "Precursor.Quantity") if c in ix), None)
    fallback = ""
    if method != "engine" and (pcol is None or "Precursor.Id" not in ix):
        fallback = (f"analysis.rollup: {method} needs Precursor.Id and Precursor.Normalised (or Precursor.Quantity) "
                    f"in the report; {qcol or 'the protein quantity'} was used instead")
        method = "engine"
    if (qcol is None and method == "engine") or "Run" not in ix or "Protein.Group" not in ix:
        raise anytable.TableError(f"{path.name}: not a DIA-NN report (needs Run, Protein.Group and PG.MaxLFQ)")
    if not rows:
        raise anytable.TableError(f"{path.name} has a header but no rows: DIA-NN reported no precursor")
    qf = _QFilter(cols, rows, ("Q.Value", "PG.Q.Value"))
    feats: dict[str, Feature] = {}
    cells: dict[tuple[str, str], float] = {}
    prec: dict[str, dict[str, dict[str, float]]] = {}
    peps: dict[str, set[str]] = {}
    runs: list[str] = []
    seen_runs: set[str] = set()
    for r in rows:
        if not qf.passes(r):
            continue
        run, pg = r[ix["Run"]], r[ix["Protein.Group"]]
        if not pg:
            continue
        if run not in seen_runs:
            seen_runs.add(run)
            runs.append(run)
        if pg not in feats:
            genes = r[ix["Genes"]] if "Genes" in ix else ""
            name = r[ix["Protein.Names"]] if "Protein.Names" in ix else ""
            feats[pg] = Feature(id=pg, label=(genes or name or pg).split(";")[0],
                                description=r[ix["First.Protein.Description"]] if "First.Protein.Description" in ix else "")
        if "Protein.Ids" in ix and (ids := r[ix["Protein.Ids"]]):
            # A later precursor may reveal a group that the first row did not.
            previous = feats[pg].protein_id
            feats[pg].protein_id = ids if previous in (None, ids) else ""
        if method == "engine":
            v = num(r[ix[qcol]])
            if v is not None and v > 0:
                cells[(pg, run)] = v
        else:
            v = num(r[ix[pcol]])
            if v is not None and v > 0:  # a precursor reported twice for a run: the larger, as diann_maxlfq does
                lv = math.log2(v)
                fmap = prec.setdefault(pg, {}).setdefault(r[ix["Precursor.Id"]], {})
                fmap[run] = max(lv, fmap.get(run, lv))
        if "Precursor.Id" in ix:
            peps.setdefault(pg, set()).add(r[ix["Precursor.Id"]])
    for pg, f in feats.items():
        f.peptides = len(peps.get(pg, ())) or None
    meta = {"engine": "DIA-NN", "evidence": "precursors"}
    dropped = f" ({qf.dropped:,} rows above it left out)" if qf.dropped else ""
    if method == "engine":
        notes = [Info(f"DIA-NN long report {path.name}: protein quantity {qcol}, precursors and protein groups at "
                      f"q ≤ {LONG_FDR:g}" + dropped)]
    else:
        cells = _rolled_up(prec, runs, method)
        meta.update(quantity=f"{_rollup.LABELS[method]} of {pcol} (Ionomos)", rollup=method)
        notes = [Info(f"DIA-NN long report {path.name}: precursors ({pcol}) rolled up to protein groups by "
                      f"{_rollup.describe(method)}, not DIA-NN's own {qcol or 'PG.MaxLFQ'}; precursors and protein "
                      f"groups at q ≤ {LONG_FDR:g}" + dropped)] + _split_note(prec, runs, method)
    notes += read_notes + qf.notes(path.name)
    if fallback:
        notes.append(fallback)
    runs_clean = {r: run_stem(r) for r in runs}
    m = _matrix_from_long(path, feats, {(i, runs_clean[r]): v for (i, r), v in cells.items()},
                          [runs_clean[r] for r in runs], {}, {}, "DIA", notes, meta)
    return m


# ---------------------------------------------------------------- MaxQuant --


def _maxquant_score(path: Path) -> float:
    if path.name != "proteinGroups.txt":
        return 0.0
    h = _header(path)
    return 0.95 if "Majority protein IDs" in h or any(x.startswith("LFQ intensity ") for x in h) else 0.6


def load_maxquant(path: Path) -> QuantMatrix:
    m = anytable.load(path, known=True)
    header = _header(path)
    reporter = any(h.startswith("Reporter intensity corrected ") for h in header) and \
        not any(h.startswith("LFQ intensity ") for h in header)
    m.exp = "TMT" if reporter else "LFQ"
    m.meta["engine"] = "MaxQuant"
    pepc = next((h for h in ("Razor + unique peptides", "Peptides", "Unique peptides") if h in header), None)
    if pepc:
        head, rows = anytable.read_table(path)
        ix = {h: j for j, h in enumerate(head)}
        idc = anytable._id_column(head, rows)
        flags = [f for f in anytable._MQ_FLAGS if f in ix]
        kept = [r for r in rows if not any(r[ix[f]].strip() == "+" for f in flags)]
        by = {r[ix[idc]].strip(): r[ix[pepc]] for r in kept}
        for f in m.features:
            v = num(by.get(f.id))
            f.peptides = int(v) if v is not None and v == int(v) else None
        m.meta["evidence"] = "peptides"
    fam = "Reporter intensity corrected" if reporter else (
        "LFQ intensity" if any(h.startswith("LFQ intensity ") for h in header) else "Intensity")
    m.meta["quantity"] = fam
    if reporter:
        m = _maxquant_plexes(m, path)
    return m


_MQ_REPORTER = re.compile(r"^Reporter intensity corrected (\d+)(?: (.+))?$")


def _maxquant_plexes(m: QuantMatrix, path: Path) -> QuantMatrix:
    """MaxQuant TMT: 'Reporter intensity corrected 3 Exp1' is channel 3 of experiment (plex) Exp1. With several
    experiments MaxQuant also writes the channel totals over experiments ('... corrected 3'): those are left out.
    Channels are numbered in kit order (from 0 in old versions); combined/txt/summary.txt names each
    experiment's raw files, which the SDRF import matches."""
    from ionomos.downstream.plex import UNASSIGNED, channel_from_index, keep_samples

    hit = {s: _MQ_REPORTER.match(m.columns.get(s, "")) for s in m.samples}
    if any(x and x.group(2) for x in hit.values()):
        keep = [j for j, s in enumerate(m.samples) if not (hit[s] and not hit[s].group(2))]
        if len(keep) < len(m.samples):
            m.notes.append(Info(f"{len(m.samples) - len(keep)} reporter columns summed over experiments were left "
                                "out (each experiment's own channels are used)"))
            m = keep_samples(m, keep)
    idx = sorted({int(x.group(1)) for s, x in hit.items() if x and s in m.condition})
    if not idx:
        return m
    base, n = min(idx), len(idx)
    channel, plex = {}, {}
    for s in m.samples:
        x = hit.get(s)
        if not x:
            continue
        channel[s] = channel_from_index(int(x.group(1)) - base, n)
        if x.group(2):
            plex[s] = x.group(2).strip()
    m.meta["channel"] = channel
    # A reporter column's number is a channel, not a sample name: nothing in the table says a channel's condition
    # (#165). As Sage's tmt.tsv without a channel map, each is 'unassigned' (one condition for all, so the analysis
    # asks instead of testing channels against each other); an SDRF or sample_conditions gives them later.
    for s in channel:
        m.condition[s] = UNASSIGNED
        m.replicate.pop(s, None)
    m.notes.append(AsksConditions(f"MaxQuant names {len(channel)} TMT channels by number only, so their condition is "
                                  f"'{UNASSIGNED}': give each its condition on the Analysis tab, with "
                                  "analysis.sample_conditions, or with an SDRF"))
    if plex:
        m.meta["plex"] = plex
        summary = path.parent / "summary.txt"
        if summary.is_file():
            try:
                head, rows = anytable.read_table(summary)
            except (anytable.TableError, OSError, UnicodeError, csv.Error):
                head, rows = [], []
            if "Raw file" in head and "Experiment" in head:
                rf, ex = head.index("Raw file"), head.index("Experiment")
                files: dict[str, list[str]] = defaultdict(list)
                for r in rows:
                    if r[rf].strip() and r[ex].strip() and r[rf].strip().lower() != "total":
                        files[r[ex].strip()].append(run_stem(r[rf].strip()))
                m.meta["runs"] = {s: files.get(p, []) for s, p in plex.items()}
    return m


# ------------------------------------------------------------- Spectronaut --


# The columns load_spectronaut reads from a Normal (long) report, in its order: (column, needed, what for). One list
# for the loader and for `ionomos spectronaut-columns` (D74): the column list a lab ticks in its report schema.
SPECTRONAUT_COLUMNS = (
    ("R.FileName", True, "the run (one column per run in the analysis)"),
    ("R.Condition", False, "the run's condition; without it, conditions come from the run names"),
    ("R.Replicate", False, "the run's replicate number"),
    ("PG.ProteinGroups", True, "the protein group (the row of the analysis)"),
    ("PG.Genes", False, "gene names, the labels in the report"),
    ("PG.ProteinDescriptions", False, "protein descriptions"),
    ("PG.ProteinNames", False, "protein names, used when there are no descriptions"),
    ("PG.Quantity", True, "the protein quantity (PG.MS2Quantity is read when PG.Quantity is not there)"),
    ("PG.Qvalue", False, "protein group q-value: rows above 1% are left out"),
    ("EG.Qvalue", False, "precursor q-value: rows above 1% are left out"),
    ("EG.PrecursorId", False, "the precursor, to count the peptides behind each protein"),
    ("FG.Quantity", False, "the precursor quantity, read only for analysis.rollup: maxlfq or median_polish (D76)"),
)
SPECTRONAUT_COLUMNS_FILE = "Ionomos_Spectronaut_report_columns.txt"


def spectronaut_columns_text() -> str:
    """The columns a Spectronaut report needs for Ionomos, and how to make Spectronaut export exactly those.

    Not a Spectronaut report schema file (.rs): that format is Spectronaut's own and not published (D74)."""
    width = max(len(c) for c, *_ in SPECTRONAUT_COLUMNS)
    rows = [f"  {c:<{width}}  {'needed  ' if need else 'optional'}  {why}" for c, need, why in SPECTRONAUT_COLUMNS]
    return "\n".join([
        "Spectronaut report for Ionomos",
        "==============================",
        "",
        "Ionomos reads a Spectronaut Normal Report (long format: one row per run and precursor). These are the",
        "columns it reads; it ignores any others, so a report made for another purpose works if it has these.",
        "",
        *rows,
        "",
        "Make a report schema with exactly these columns, once, in Spectronaut:",
        "  1. Open the Report perspective and pick a Normal Report schema in the schema tree as the start",
        "     (one of Spectronaut's preconfigured schemas).",
        "  2. In the column chooser, untick what you do not need and tick each column above; the search field",
        "     below the column chooser finds a column by its name. Run columns (R.) are under Run, PG. under",
        "     Protein Group, EG. under Elution Group.",
        "  3. Save it as your own schema (for example 'Ionomos'): it appears in the schema tree from then on.",
        "  4. Export Report... (bottom left) as a tab- or comma-separated text file.",
        "",
        "Then: ionomos analyze <the exported file>   (or the Analysis tab's Table... button).",
        "",
        "Without R.Condition the conditions are read from the run names (DMSO_1, Drug_2 ...) and can be set on",
        "the Analysis tab or in experiment.yaml (sample_conditions). The q-value columns let Ionomos apply its 1%",
        "filter; without them every row is used. A Run Pivot Report with PG.Quantity as the cell value",
        "(<run>.PG.Quantity columns) is read too, but has no conditions and no q-values.",
        "",
        "Spectronaut can save a report schema as a file (.rs) to share it or to give it to its command line",
        "(-rs). Ionomos does not ship one: the .rs format is Spectronaut's own and is not published, so this list",
        "is the reference. Save your schema from Spectronaut once it is made, and share that file in the lab.",
        "",
    ])


def _spectronaut_score(path: Path) -> float:
    h = _header(path)
    if {"PG.ProteinGroups", "R.FileName"} <= set(h) and any(x in h for x in ("PG.Quantity", "PG.MS2Quantity")):
        return 0.9
    if any(re.match(r"^(?:\[\d+\]\s*)?.+\.PG\.Quantity$", x) for x in h):
        return 0.85
    return 0.0


def load_spectronaut(path: Path, rollup: str = "auto") -> QuantMatrix:
    """Spectronaut's long (Normal) report -> protein matrix of PG.Quantity per run, or a pivot report.

    rollup (analysis.rollup, D76): auto keeps Spectronaut's PG.Quantity; median_polish or maxlfq rolls the
    precursors (FG.Quantity per EG.PrecursorId) up to the protein groups with Ionomos' own code."""
    h = _header(path)
    method = _rollup.resolve(rollup, "engine")
    if "R.FileName" not in h:  # pivot report: the any-table loader reads <run>.PG.Quantity columns
        m = anytable.load(path, known=True)
        m.exp, m.meta["engine"], m.meta["quantity"] = "DIA", "Spectronaut", "PG.Quantity (pivot report)"
        if method != "engine":
            m.notes.append(f"analysis.rollup: {method} was not used: a pivot report holds proteins already")
        return m
    qcol = "PG.Quantity" if "PG.Quantity" in h else "PG.MS2Quantity"
    fallback = ""
    if method != "engine" and not {"FG.Quantity", "EG.PrecursorId"} <= set(h):
        fallback = (f"analysis.rollup: {method} needs EG.PrecursorId and FG.Quantity in the report; {qcol} was used "
                    "instead (ionomos spectronaut-columns lists them)")
        method = "engine"
    want = [qcol if c == "PG.Quantity" else c for c, _need, _why in SPECTRONAUT_COLUMNS]
    read_notes: list[str] = []
    cols, rows = _read_long(path, want, read_notes, need=("R.FileName", "PG.ProteinGroups", qcol))
    if not rows:
        raise anytable.TableError(f"{path.name} has a header but no rows: the report holds no precursor")
    ix = {c: j for j, c in enumerate(cols)}
    qf = _QFilter(cols, rows, ("PG.Qvalue", "EG.Qvalue"))
    prec: dict[str, dict[str, dict[str, float]]] = {}
    feats: dict[str, Feature] = {}
    cells: dict[tuple[str, str], float] = {}
    cond: dict[str, str] = {}
    rep: dict[str, int] = {}
    runs: list[str] = []
    peps: dict[str, set[str]] = {}
    for r in rows:
        if not qf.passes(r):
            continue
        run, pg = r[ix["R.FileName"]], r[ix["PG.ProteinGroups"]]
        if not pg:
            continue
        if run not in cond and run not in runs:
            runs.append(run)
        if "R.Condition" in ix and r[ix["R.Condition"]]:
            cond[run] = r[ix["R.Condition"]].strip()
        if "R.Replicate" in ix:
            rv = num(r[ix["R.Replicate"]])
            if rv is not None and rv == int(rv):
                rep[run] = int(rv)
        if pg not in feats:
            genes = r[ix["PG.Genes"]] if "PG.Genes" in ix else ""
            desc = r[ix["PG.ProteinDescriptions"]] if "PG.ProteinDescriptions" in ix else (
                r[ix["PG.ProteinNames"]] if "PG.ProteinNames" in ix else "")
            feats[pg] = Feature(id=pg, label=(genes or pg).split(";")[0], description=desc)
        if method == "engine":
            v = num(r[ix[qcol]])
            if v is not None and v > 0:
                cells[(pg, run)] = v
        else:  # a fragment-level report repeats FG.Quantity on every fragment row of its precursor
            v = num(r[ix["FG.Quantity"]])
            if v is not None and v > 0:
                lv = math.log2(v)
                fmap = prec.setdefault(pg, {}).setdefault(r[ix["EG.PrecursorId"]], {})
                fmap[run] = max(lv, fmap.get(run, lv))
        if "EG.PrecursorId" in ix:
            peps.setdefault(pg, set()).add(r[ix["EG.PrecursorId"]])
    for pg, f in feats.items():
        f.peptides = len(peps.get(pg, ())) or None
    meta = {"engine": "Spectronaut", "evidence": "precursors", "quantity": qcol}
    dropped = f"; {qf.dropped:,} rows above q {LONG_FDR:g} left out" if qf.dropped else ""
    if method == "engine":
        notes = [Info(f"Spectronaut report {path.name}: protein quantity {qcol}; conditions and replicates from "
                      f"R.Condition / R.Replicate" + dropped)]
    else:
        cells = _rolled_up(prec, runs, method)
        meta.update(quantity=f"{_rollup.LABELS[method]} of FG.Quantity (Ionomos)", rollup=method)
        notes = [Info(f"Spectronaut report {path.name}: precursors (FG.Quantity) rolled up to protein groups by "
                      f"{_rollup.describe(method)}, not Spectronaut's {qcol}; conditions and replicates from "
                      f"R.Condition / R.Replicate" + dropped)] + _split_note(prec, runs, method)
    notes += read_notes + qf.notes(path.name)
    if fallback:
        notes.append(fallback)
    return _matrix_from_long(path, feats, cells, runs, cond, rep, "DIA", notes, meta)


# ---------------------------------------------------------------- AlphaDIA --


def _alphadia_score(path: Path) -> float:
    return 0.9 if path.name.lower() in ("pg.matrix.tsv", "pg.matrix.parquet", "protein_groups.tsv") and \
        (path.suffix.lower() == ".parquet" or (_header(path)[:1] in (["pg"], ["pg.name"], ["protein_group"]))) else 0.0


def load_alphadia(path: Path) -> QuantMatrix:
    if path.suffix.lower() == ".parquet":
        raise anytable.TableError(f"{path.name}: read AlphaDIA's pg.matrix.tsv instead (the Parquet matrix "
                                  "needs pyarrow and is the same numbers)")
    m = anytable.load(path, known=True)
    m.exp, m.meta["engine"], m.meta["quantity"] = "DIA", "AlphaDIA", "pg.matrix (MaxLFQ-style)"
    return m


# ---------------------------------------------------------- MSstats format --

_MSSTATS_NEED = {"ProteinName", "Run", "Intensity", "Condition", "BioReplicate"}


def _msstats_score(path: Path) -> float:
    h = set(_header(path))
    if not _MSSTATS_NEED <= h or {"Channel", "Mixture"} <= h:  # MSstatsTMT has its own adapter
        return 0.0
    return 0.9 if ("PeptideSequence" in h or "PeptideModifiedSequence" in h) else 0.6


def median_polish(rows: list[list[float | None]], iters: int = 10, eps: float = 0.01) -> list[float | None]:
    """Tukey median polish of features x runs (log2): returns overall + run effect per run, the protein
    summary MSstats uses (summaryMethod = "TMP"). Runs with no value stay None."""
    import statistics

    if not rows:
        return []
    nr, nc = len(rows), len(rows[0])
    z = [list(r) for r in rows]
    t = 0.0
    re_ = [0.0] * nr
    ce = [0.0] * nc
    old = math.inf
    for _ in range(iters):
        for i in range(nr):
            obs = [v for v in z[i] if v is not None]
            if obs:
                d = statistics.median(obs)
                re_[i] += d
                z[i] = [None if v is None else v - d for v in z[i]]
        d = statistics.median(ce) if ce else 0.0
        ce = [c - d for c in ce]
        t += d
        for j in range(nc):
            obs = [z[i][j] for i in range(nr) if z[i][j] is not None]
            if obs:
                d = statistics.median(obs)
                ce[j] += d
                for i in range(nr):
                    if z[i][j] is not None:
                        z[i][j] -= d
        d = statistics.median(re_) if re_ else 0.0
        re_ = [r - d for r in re_]
        t += d
        new = sum(abs(v) for r in z for v in r if v is not None)
        if new == 0 or abs(new - old) <= eps * new:
            break
        old = new
    present = [any(rows[i][j] is not None for i in range(nr)) for j in range(nc)]
    return [t + ce[j] if present[j] else None for j in range(nc)]


def load_msstats(path: Path, rollup: str = "auto") -> QuantMatrix:
    """MSstats long format -> protein matrix: per protein, log2 feature intensities (feature = peptide,
    charge, fragment, product charge) summarised per run by Tukey median polish (MSstats' default; rollup:
    maxlfq for MaxLFQ, D76). Label-free (IsotopeLabelType L) only; heavy-labelled reference rows are left out."""
    h = _header(path)
    if "Channel" in h and "Mixture" in h:
        return load_msstats_tmt(path)
    pep ="PeptideModifiedSequence" if "PeptideModifiedSequence" in h else "PeptideSequence"
    want = ["ProteinName", pep, "PrecursorCharge", "FragmentIon", "ProductCharge", "IsotopeLabelType", "Condition",
            "BioReplicate", "Run", "Intensity"]
    read_notes: list[str] = []
    cols, rows = _read_long(path, want, read_notes, need=("ProteinName", "Condition", "Run", "Intensity"))
    if not rows:
        raise anytable.TableError(f"{path.name} has a header but no rows")
    ix = {c: j for j, c in enumerate(cols)}
    by: dict[str, dict[str, dict[str, float]]] = {}
    cond: dict[str, str] = {}
    rep: dict[str, int] = {}
    runs: list[str] = []
    heavy = 0
    for r in rows:
        if "IsotopeLabelType" in ix and r[ix["IsotopeLabelType"]].strip().upper() not in ("L", "LIGHT", ""):
            heavy += 1
            continue
        prot, run = r[ix["ProteinName"]], r[ix["Run"]]
        if not prot or not run:
            continue
        if run not in cond:
            runs.append(run)
            cond[run] = r[ix["Condition"]].strip()
            rv = num(r[ix["BioReplicate"]]) if "BioReplicate" in ix else None
            if rv is not None and rv == int(rv):
                rep[run] = int(rv)
        feat = "|".join(r[ix[c]] for c in (pep, "PrecursorCharge", "FragmentIon", "ProductCharge") if c in ix)
        v = num(r[ix["Intensity"]])
        if v is not None and v > 1:  # MSstats treats intensities <= 1 as missing
            by.setdefault(prot, {}).setdefault(feat, {})[run] = math.log2(v)
    if not by:
        raise anytable.TableError(f"{path.name}: MSstats format, but no light row has an intensity above 1 (MSstats "
                                  "counts lower ones as missing)" + ("; " + "; ".join(read_notes) if read_notes else ""))
    method = _rollup.resolve(rollup, "median_polish")
    feats: dict[str, Feature] = {}
    cells: dict[tuple[str, str], float] = {}
    for prot, fmap in by.items():
        mat = [[fmap[f].get(run) for run in runs] for f in fmap]
        summ = _rollup.summarise(mat, method)
        feats[prot] = Feature(id=prot, label=prot.split("|")[-1].split("_")[0] if "|" in prot else prot.split(";")[0],
                              peptides=len({f.split("|")[0] for f in fmap}))
        for run, s in zip(runs, summ, strict=True):
            if s is not None:
                cells[(prot, run)] = 2 ** s
    how = "Tukey median polish (MSstats' default)" if method == "median_polish" else _rollup.describe(method)
    notes = [Info(f"MSstats-format {path.name}: {len(feats):,} proteins summarised from "
                  f"{sum(len(v) for v in by.values()):,} features by {how}"
                  + (f"; {heavy:,} heavy / reference rows left out" if heavy else ""))] \
        + _split_note(by, runs, method) + read_notes
    samples_cond = {r: cond[r] for r in runs if cond.get(r)}
    return _matrix_from_long(path, feats, cells, runs, samples_cond, rep, "LFQ", notes,
                             {"engine": "MSstats format", "evidence": "peptides",
                              "quantity": "median polish (TMP)" if method == "median_polish" else "MaxLFQ",
                              "rollup": method})


# ------------------------------------------------------- MSstatsTMT format --

_MSSTATS_TMT_NEED = {"ProteinName", "Mixture", "Run", "Channel", "Intensity"}
_TMT_SKIP = ("norm", "empty")  # MSstatsTMT's reference channels (Condition 'Norm') and empty channels


def _msstats_tmt_score(path: Path) -> float:
    h = set(_header(path))
    if not _MSSTATS_TMT_NEED <= h:
        return 0.0
    return 0.92 if {"Condition", "BioReplicate"} <= h and ("PeptideSequence" in h or "PSM" in h) else 0.7


def _channel_labels(channels: list[str]) -> dict[str, str]:
    """MSstatsTMT Channel values -> kit labels: '127N' stays; OpenMS / quantms write 1..n (or channel.1): the n-th
    channel of the kit."""
    from ionomos.downstream.plex import TMT_ORDERS, channel_key

    idx = {c: re.fullmatch(r"(?i)(?:channel[._ ]?)?(\d{1,2})", c.strip()) for c in channels}
    if channels and all(idx.values()):
        n = max(int(x.group(1)) for x in idx.values())
        n = next((k for k in sorted(TMT_ORDERS) if k >= n and k != 8 and k != 4), n)
        return {c: (TMT_ORDERS[n][int(idx[c].group(1)) - 1] if n in TMT_ORDERS and 1 <= int(idx[c].group(1)) <= n
                    else c) for c in channels}
    return {c: channel_key(c) or c for c in channels}


def msstats_tmt_summary(cols: list[str], rows: list[list[str]]) -> dict:
    """MSstatsTMT's proteinSummarization(method = "MedianPolish", global_norm = TRUE, reference_norm = TRUE) on
    MSstatsTMT-format rows, before its Norm / Empty channels are removed. Checked against MSstatsTMT 2.20 in
    tests (tests/golden/msstatstmt/). Steps, as in MSstatsTMT / MSstatsConvert:

      features         PeptideSequence + Charge; several PSMs of a feature in one run: the one with the largest
                       total intensity is kept; intensities <= 0 are missing
      fractions        runs of one Mixture + TechRepMixture are fractions (MSstatsConvert .handleFractionsTMT): a
                       feature seen in several keeps the fraction with the largest mean (then sum, then max)
                       intensity, and the run becomes '<Mixture>_<TechRepMixture>'
      log2, global     every run x channel median of log2 intensities is moved to the median of those medians;
      norm             values below log2(1) after it are missing
      summary          per protein and run, Tukey median polish of features x channels: overall + channel effect
      reference norm   per protein, each run is shifted so the mean of its Norm channels equals the median of
                       those means over runs (only for proteins with Norm values in more than one run; a run
                       without one then has no values)
    Not ported: MSstats' model-based imputation of censored values (MBimpute; MSstatsTMT's default "msstats"
    summary); missing values stay missing, like method = "MedianPolish".

    Returns {"abundance": {protein: {(run, channel): log2}}, "before": same before reference norm,
             "annotation": {(run, channel): (mixture, techrep, condition, bioreplicate)}, "runs_of": {run: [stems]},
             "channels": [...], "notes": [...], "normalised": bool}."""
    ix = {c: j for j, c in enumerate(cols)}
    charge = "Charge" if "Charge" in ix else "PrecursorCharge" if "PrecursorCharge" in ix else None

    def get(r, c, default=""):
        return r[ix[c]].strip() if c in ix else default

    psms: dict[tuple, dict[str, dict[str, float]]] = defaultdict(lambda: defaultdict(dict))
    annot: dict[tuple, tuple] = {}
    run_info: dict[str, tuple] = {}
    channels: list[str] = []
    for r in rows:
        prot, run, ch = get(r, "ProteinName"), get(r, "Run"), get(r, "Channel")
        if not prot or not run or not ch:
            continue
        mix, tech = get(r, "Mixture"), get(r, "TechRepMixture", "1") or "1"
        run_info.setdefault(run, (mix, tech, get(r, "Fraction", "") or "1"))
        if ch not in channels:
            channels.append(ch)
        annot.setdefault((f"{mix}_{tech}", ch), (mix, tech, get(r, "Condition"), get(r, "BioReplicate")))
        feat = "_".join(x for x in (get(r, "PeptideSequence"), get(r, charge) if charge else "") if x) or get(r, "PSM")
        psm = get(r, "PSM") or feat
        v = num(get(r, "Intensity"))
        if v is not None and v > 0:
            cell = psms[(run, prot, feat)][psm]
            cell[ch] = max(v, cell.get(ch, 0.0))
    return _tmt_summarise(psms, annot, run_info, channels)


def _tmt_summarise(psms: dict, annot: dict, run_info: dict, channels: list[str], reference_norm: bool = True) -> dict:
    """msstats_tmt_summary() from its parsed rows on, shared with Sage's tmt.tsv (load_sage_tmt):
    psms {(run, protein, feature): {psm: {channel: linear}}}, annot {('<mixture>_<techrep>', channel): (mixture,
    techrep, condition, bioreplicate)}, run_info {run: (mixture, techrep, fraction)}. reference_norm False leaves
    the runs as the median polish made them ("before"), for plexes that plex.py puts on one scale (IRS)."""
    import statistics

    notes: list[str] = []
    # one PSM per feature and run: the one with the largest total intensity
    feat_run: dict[tuple, dict[str, float]] = {}
    multi = 0
    for key, by_psm in psms.items():
        if len(by_psm) > 1:
            multi += 1
        feat_run[key] = max(by_psm.values(), key=lambda d: sum(d.values()))
    if multi:
        notes.append(Info(f"{multi:,} features had several PSMs in a run; the one with the largest total intensity was "
                          "kept"))
    # fractions: runs of one mixture + technical replicate
    by_tech: dict[str, list[str]] = defaultdict(list)
    for run, (mix, tech, _f) in run_info.items():
        by_tech[f"{mix}_{tech}"].append(run)
    data: dict[tuple, dict[str, float]] = {}  # (techrun, protein, feature) -> {channel: linear}
    cand: dict[tuple, list[dict[str, float]]] = defaultdict(list)
    for (run, prot, feat), vals in feat_run.items():
        mix, tech, _f = run_info[run]
        cand[(f"{mix}_{tech}", prot, feat)].append(vals)
    merged = 0
    for key, options in cand.items():
        if len(options) == 1:
            data[key] = options[0]
            continue
        merged += 1
        chosen = options
        for agg in (lambda d: sum(d.values()) / len(d), lambda d: sum(d.values()), lambda d: max(d.values())):
            best = max(agg(d) for d in chosen)
            chosen = [d for d in chosen if agg(d) == best]
            if len(chosen) == 1:
                break
        if len(chosen) == 1:
            data[key] = chosen[0]
        else:  # still tied: the mean per channel
            data[key] = {c: sum(d[c] for d in chosen if c in d) / sum(c in d for d in chosen)
                         for c in {c for d in chosen for c in d}}
    fractionated = sorted(t for t, rs in by_tech.items() if len(rs) > 1)
    if fractionated:
        notes.append(Info(f"fractions combined within {len(fractionated)} mixture run(s) ({merged:,} features seen in "
                          "several fractions kept the fraction with the largest mean intensity, as MSstatsConvert)"))
    # log2 and global median normalisation between run x channel
    logv = {k: {c: math.log2(v) for c, v in d.items() if v >= 1} for k, d in data.items()}  # < 1: NA in MSstatsTMT
    per: dict[tuple, list[float]] = defaultdict(list)
    for (tr, _p, _f), d in logv.items():
        for c, v in d.items():
            per[(tr, c)].append(v)
    meds = {k: statistics.median(v) for k, v in per.items() if v}
    base = statistics.median(meds.values()) if meds else 0.0
    for (tr, _p, _f), d in logv.items():
        for c in list(d):
            x = d[c] + base - meds[(tr, c)]
            if x < 0:  # 2^x < 1: MSstatsTMT turns it into NA
                del d[c]
            else:
                d[c] = x
    # median polish per protein and run
    order = list(channels)
    by_prot: dict[str, dict[str, list[dict[str, float]]]] = defaultdict(lambda: defaultdict(list))
    for (tr, p, _f), d in logv.items():
        if d:
            by_prot[p][tr].append(d)
    before: dict[str, dict[tuple, float]] = {}
    for p, runs in by_prot.items():
        out: dict[tuple, float] = {}
        for tr, feats in runs.items():
            summ = median_polish([[d.get(c) for c in order] for d in feats])
            for c, v in zip(order, summ, strict=True):
                if v is not None:
                    out[(tr, c)] = v
        before[p] = out
    # reference normalisation between runs on the Norm channels
    is_norm = {k: (a[2].lower() == "norm") for k, a in annot.items()}
    after: dict[str, dict[tuple, float]] = {}
    normalised = reference_norm and len(by_tech) > 1 and any(is_norm.values())
    for p, ab in before.items():
        if not normalised:
            after[p] = dict(ab)
            continue
        runs_with = {tr for (tr, c) in ab}
        norm_by_run: dict[str, list[float]] = defaultdict(list)
        for (tr, c), v in ab.items():
            if is_norm.get((tr, c)):
                norm_by_run[tr].append(v)
        if len(runs_with) > 1 and len(norm_by_run) > 1:
            nab = {tr: sum(v) / len(v) for tr, v in norm_by_run.items()}
            med = statistics.median(nab.values())
            after[p] = {(tr, c): v + med - nab[tr] for (tr, c), v in ab.items() if tr in nab}
        else:
            after[p] = dict(ab)
    if reference_norm and len(by_tech) > 1 and not any(is_norm.values()):
        notes.append("no 'Norm' channel (Condition Norm) in the MSstatsTMT table, so MSstatsTMT's normalisation "
                     "between runs could not be applied")
    runs_of: dict[str, list[str]] = defaultdict(list)
    for run, (mix, _t, _f) in run_info.items():
        runs_of[mix].append(run_stem(run))
    return {"abundance": after, "before": before, "annotation": annot, "runs_of": dict(runs_of),
            "channels": order, "notes": notes, "normalised": normalised, "runs": len(by_tech)}


def load_msstats_tmt(path: Path) -> QuantMatrix:
    """MSstatsTMT format (ProteinName, PeptideSequence, Charge, PSM, Mixture, TechRepMixture, Run, Channel,
    Condition, BioReplicate, Intensity; from MSstatsTMT's converters, quantms / OpenMS, FragPipe's
    philosopher): proteins summarised as msstats_tmt_summary() does, then one sample per mixture and channel:
    technical replicates of a mixture are averaged (log2), Norm and Empty channels are left out. The plexes are
    already on one scale (the reference normalisation), so the IRS step (plex.py) is not applied again."""
    want = ["ProteinName", "PeptideSequence", "Charge", "PrecursorCharge", "PSM", "Mixture", "TechRepMixture", "Run",
            "Fraction", "Channel", "Condition", "BioReplicate", "Intensity"]
    read_notes: list[str] = []
    cols, rows = _read_long(path, want, read_notes)
    if not {"ProteinName", "Mixture", "Run", "Channel", "Intensity"} <= set(cols):
        raise anytable.TableError(f"{path.name}: not MSstatsTMT format (needs ProteinName, Mixture, Run, Channel, "
                                  "Intensity)")
    if not rows:
        raise anytable.TableError(f"{path.name} has a header but no rows")
    s = msstats_tmt_summary(cols, rows)
    if not any(s["abundance"].values()):
        raise anytable.TableError(f"{path.name}: MSstatsTMT format, but no protein has a usable intensity"
                                  + ("; " + "; ".join(read_notes) if read_notes else ""))
    labels = _channel_labels(s["channels"])
    keys: list[tuple[str, str]] = []  # (mixture, channel) samples, in mixture order then channel order
    info: dict[tuple, tuple] = {}
    for (_tr, ch), (mix, _tech, cond, bio) in s["annotation"].items():
        if cond.strip().lower() in _TMT_SKIP:
            continue
        if (mix, ch) not in info:
            keys.append((mix, ch))
            info[(mix, ch)] = (cond, bio)
    mix_order = list(dict.fromkeys(a[0] for a in s["annotation"].values()))
    keys.sort(key=lambda k: (mix_order.index(k[0]), s["channels"].index(k[1])))
    name = {k: f"{k[0]}_{labels[k[1]]}" for k in keys}

    def per_sample(table: dict) -> dict[tuple[str, str], float]:
        """(protein, sample) -> linear, technical replicates of a mixture averaged in log2."""
        acc: dict[tuple, list[float]] = defaultdict(list)
        for p, ab in table.items():
            for (tr, ch), v in ab.items():
                mix = s["annotation"][(tr, ch)][0]
                if (mix, ch) in name:
                    acc[(p, name[(mix, ch)])].append(v)
        return {k: 2 ** (sum(v) / len(v)) for k, v in acc.items()}

    feats = {p: Feature(id=p, label=p.split("|")[-1].split("_")[0] if "|" in p else p.split(";")[0])
             for p in s["abundance"]}
    peps: dict[str, set[str]] = defaultdict(set)
    pix = cols.index("PeptideSequence") if "PeptideSequence" in cols else None
    if pix is not None:
        prix = cols.index("ProteinName")
        for r in rows:
            peps[r[prix].strip()].add(r[pix])
        for p, f in feats.items():
            f.peptides = len(peps.get(p, ())) or None
    techreps = s["runs"] > len(mix_order)
    notes = [Info(f"MSstatsTMT-format {path.name}: {len(feats):,} proteins in {len(mix_order)} mixture(s), "
                  "summarised as MSstatsTMT's proteinSummarization (median polish per run, global median and "
                  "reference-channel normalisation; no model-based imputation)")] + s["notes"] + read_notes
    if techreps:
        notes.append(Info("technical replicates of a mixture were averaged (log2) into one sample per channel"))
    samples = [name[k] for k in keys]
    cond = {name[k]: info[k][0] for k in keys if info[k][0]}
    m = _matrix_from_long(path, feats, per_sample(s["abundance"]), samples, cond, {}, "TMT", notes,
                          {"engine": "MSstatsTMT format", "evidence": "peptides",
                           "quantity": "median polish (MSstatsTMT MedianPolish)"})
    counts: dict[str, int] = defaultdict(int)
    for k in keys:
        c, bio = info[k]
        counts[c] += 1
        m.replicate[name[k]] = int(bio) if bio.isdecimal() else counts[c]
    m.meta.update({"plex": {name[k]: k[0] for k in keys}, "channel": {name[k]: labels[k[1]] for k in keys},
                   "runs": {name[k]: s["runs_of"].get(k[0], []) for k in keys}, "conditions_from": "engine"})
    if s["normalised"]:
        bef = per_sample(s["before"])
        ids = list(feats)
        m.meta["bridge_before"] = {"ids": ids, "samples": list(samples),
                                   "values": [[_log2(bef.get((i, x))) for x in samples] for i in ids]}
        m.meta["bridge"] = {"method": "MSstatsTMT reference normalisation (Norm channels)", "applied": True,
                            "plexes": {mx: sum(1 for k in keys if k[0] == mx) for mx in mix_order},
                            "reference": ["Condition Norm"], "reference_from": "MSstatsTMT Condition",
                            "center": "median of the runs' Norm means (MSstatsTMT)"}
    return m


# ---------------------------------------------------------- Proteome Discoverer --

# 'Abundances (Normalized): F1: Sample, DMSO' and 'Abundance: F1: 126, Sample, DMSO' (TMT: file F1, channel 126)
_PD_COL = re.compile(r"^Abundances?(?: \((?:Normalized|Grouped)\))?:\s*(F\d+):\s*([^,]+)(?:,\s*(.*))?$", re.I)


def _pd_score(path: Path) -> float:
    h = _header(path)
    return 0.85 if "Accession" in h and any(_PD_COL.match(x) for x in h) else 0.0


def load_pd(path: Path) -> QuantMatrix:
    """Proteome Discoverer Proteins export: Abundances (Normalized) preferred, else Abundance columns.
    'Abundance: F1: 126, Sample, DMSO' -> condition DMSO (the text after the sample type)."""
    m = anytable.load(path, known=True)
    header = _header(path)
    fam = [h for h in header if _PD_COL.match(h) and "normalized" in h.lower()] or [h for h in header if _PD_COL.match(h)]
    used = set(m.columns.values())
    rep_count: dict[str, int] = {}
    rename = {}
    for s in m.samples:
        col = m.columns.get(s, "")
        mm = _PD_COL.match(col)
        if not mm or col not in used or col not in fam:
            continue
        parts = [x.strip() for x in (mm.group(3) or "").split(",") if x.strip()]
        c = (parts[-1] if parts else mm.group(2).strip()) or s
        rep_count[c] = rep_count.get(c, 0) + 1
        rename[s] = (f"{c}_{rep_count[c]}", c, rep_count[c])
    if rename:
        new = [rename.get(s, (s, m.condition[s], m.replicate.get(s)))[0] for s in m.samples]
        m.columns = {rename.get(s, (s,))[0]: m.columns[s] for s in m.samples}
        m.condition = {rename.get(s, (s, m.condition[s]))[0]: rename.get(s, (s, m.condition[s]))[1] for s in m.samples}
        m.replicate = {rename[s][0]: rename[s][2] for s in m.samples if s in rename}
        m.samples = new
    m.exp = "TMT" if any(re.search(r"\b1[23]\d[NC]?\b", c) for c in m.columns.values()) else "LFQ"
    if rename:
        m.meta["conditions_from"] = "engine"
    if m.exp == "TMT":  # 'Abundance: F1: 126, ...': file F1 is the plex, 126 the channel (plex.py IRS)
        from ionomos.downstream.plex import channel_key

        cols = {s: _PD_COL.match(m.columns.get(s, "")) for s in m.samples}
        m.meta["channel"] = {s: channel_key(x.group(2)) for s, x in cols.items() if x and channel_key(x.group(2))}
        m.meta["plex"] = {s: x.group(1) for s, x in cols.items() if x and s in m.meta["channel"]}
    m.meta["engine"] = "Proteome Discoverer"
    m.meta["quantity"] = "Abundances (Normalized)" if any("normalized" in c.lower() for c in m.columns.values()) else "Abundance"
    return m


# -------------------------------------------------------------------- Sage --

_SAGE_META = ("peptide", "charge", "proteins", "q_value", "score", "spectral_angle")
_UNIPROT = re.compile(r"^(?:sp|tr)\|([^|]+)\|(\S+)$")


def _sage_score(path: Path) -> float:
    h = _header(path)
    return 0.95 if h[:1] == ["peptide"] and {"proteins", "q_value", "spectral_angle"} <= set(h) else 0.0


def _sage_settings(folder: Path) -> dict:
    """results.json, Sage's record of the search (version and every parameter), next to lfq.tsv; {} without it."""
    import json

    try:
        data = json.loads((folder / "results.json").read_text(encoding="utf-8", errors="replace"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _sage_db(settings: dict) -> dict:
    """results.json's "database" section, {} when it is missing or not a section (a hand-edited or damaged file)."""
    db = settings.get("database")
    return db if isinstance(db, dict) else {}


def _sage_protein_q(path: Path) -> dict[str, float]:
    """peptide -> the best protein q-value of its target PSMs in results.sage.tsv (read line by line: the
    table has a row per PSM)."""
    out: dict[str, float] = {}
    try:
        with open_text(path) as fh:
            rd = text_rows(fh)
            head = next(rd, [])
            if "peptide" not in head or "protein_q" not in head:
                return {}
            pi, qi = head.index("peptide"), head.index("protein_q")
            li = head.index("label") if "label" in head else None
            for r in rd:
                if len(r) <= max(pi, qi) or (li is not None and len(r) > li and r[li].strip() == "-1"):
                    continue
                q = num(r[qi])
                if q is not None and q < out.get(r[pi], math.inf):
                    out[r[pi]] = q
    except (OSError, csv.Error):
        return {}
    return out


def _fasta_names(path: Path, limit_bytes: int = 1024**3) -> dict[str, tuple[str, str]]:
    """UniProt accession -> (gene name, description) from a FASTA's header lines; {} when it can't be read. Headers
    are read by fastasource.fasta_headers: a leading UTF-8 byte-order mark skipped, bounded memory on any file."""
    from ionomos.fastasource import fasta_headers

    out: dict[str, tuple[str, str]] = {}
    try:
        if not path.is_file() or path.stat().st_size > limit_bytes:
            return out
        with open(path, "rb") as fh:
            for raw in fasta_headers(fh):
                m = re.match(r"^(?:sp|tr)\|([^|]+)\|\S+\s*(.*)$", raw.decode("utf-8", "replace").rstrip())
                if not m:
                    continue
                rest = m.group(2)
                gene = re.search(r"\bGN=(\S+)", rest)
                out[m.group(1)] = (gene.group(1) if gene else "", re.split(r"\s(?:OS|OX|GN|PE|SV)=", rest)[0].strip())
    except OSError:
        return {}
    return out


def razor_groups(pep_prots: dict[str, tuple[str, ...]]) -> dict[str, tuple[str, ...]]:
    """peptide -> its protein group, by Occam's razor (as MaxQuant's razor peptides): proteins identified by
    exactly the same peptides are one group; a peptide shared between groups goes to the group with the most
    peptides (ties: the first by name). A group left with no peptide of its own disappears."""
    by_prot: dict[str, set[str]] = defaultdict(set)
    for pep, prots in pep_prots.items():
        for p in prots:
            by_prot[p].add(pep)
    same: dict[frozenset, list[str]] = defaultdict(list)
    for p, peps in by_prot.items():
        same[frozenset(peps)].append(p)
    group_of: dict[str, tuple[str, ...]] = {}
    size: dict[tuple[str, ...], int] = {}
    for peps, prots in same.items():
        g = tuple(sorted(prots))
        size[g] = len(peps)
        for p in prots:
            group_of[p] = g
    return {pep: min({group_of[p] for p in prots}, key=lambda g: (-size[g], g)) for pep, prots in pep_prots.items()}


def _sage_group(g: tuple[str, ...], names: dict[str, tuple[str, str]]) -> tuple[str, str, str]:
    """A protein group -> (id 'P1;P2', label, description): the gene name and description from the FASTA, else
    the UniProt entry name."""
    parsed = [_UNIPROT.match(p) for p in g]
    acc = [m_.group(1) if m_ else p for m_, p in zip(parsed, g, strict=True)]
    gene, desc = names.get(acc[0], ("", ""))
    return ";".join(acc), gene or (parsed[0].group(2).split("_")[0] if parsed[0] else g[0]), desc


def load_sage(path: Path, sample_map: dict[str, tuple[str, int]] | None = None, rollup: str = "auto") -> QuantMatrix:
    """Sage's lfq.tsv (a row per peptide ion, a column per file) -> protein matrix.

      filters    peptide q-value <= 1% (lfq.tsv q_value); with results.sage.tsv beside it, also the peptide's
                 best protein q-value <= 1%; decoy proteins are left out
      samples    sample_map (file stem -> (condition, replicate), the watcher's manifest): the files of one
                 sample are its fractions, and their intensities are added; without it, one sample per file
      proteins   razor_groups(); gene names and descriptions from the search's FASTA when it is still there
      quantity   per protein group, Tukey median polish of log2 ion intensities over the samples (the summary
                 MSstats uses), from the ions assigned to the group; rollup: maxlfq for MaxLFQ instead (D76)"""
    from ionomos.downstream.doctor import suggest_conditions
    from ionomos.downstream.quant import match_run_stem

    read_notes: list[str] = []
    header, rows = anytable.read_table(path, read_notes)
    ix: dict[str, int] = {}
    for j, h in enumerate(header):  # a column named twice: the first is read (each is one file's intensities)
        ix.setdefault(h, j)
    if not {"peptide", "proteins"} <= set(ix):
        raise anytable.TableError(f"{path.name}: not Sage's lfq.tsv (needs peptide, proteins and a column per file)")
    files = list(dict.fromkeys(h for h in header if h and h not in _SAGE_META))
    twice = sorted({h for h in header if h in files and header.count(h) > 1})
    if twice:
        read_notes.append(f"{path.name}: the column(s) {', '.join(twice)} appear more than once; the first of each was "
                          "read (adding both would double that file's intensities)")
    if not files:
        raise anytable.TableError(f"{path.name}: Sage's lfq.tsv has no file columns")
    settings = _sage_settings(path.parent)
    decoy = str(_sage_db(settings).get("decoy_tag") or "rev_")
    results = path.parent / "results.sage.tsv"
    prot_q = _sage_protein_q(results) if results.is_file() else {}
    sample_map = sample_map or {}

    # files -> samples (fractions of a sample share one)
    stems = {f: run_stem(re.sub(r"(?i)\.gz(ip)?$", "", f)) for f in files}
    sample_of: dict[str, str] = {}
    cond: dict[str, str] = {}
    reps: dict[str, int] = {}
    runs: dict[str, list[str]] = defaultdict(list)
    unmatched, matched = [], set()
    for f in files:
        key = match_run_stem(stems[f], sample_map) if sample_map else None
        if key is not None:
            matched.add(key)
            c, rep = sample_map[key]
            s = f"{c}_{rep}"
            cond[s], reps[s] = c, int(rep)
        else:
            s = stems[f]
            if sample_map:
                unmatched.append(s)
        sample_of[f] = s
        runs[s].append(key if key is not None else stems[f])
    samples = list(dict.fromkeys(sample_of[f] for f in files))
    guessed = suggest_conditions([s for s in samples if s not in cond])
    for s in samples:
        if s not in cond:
            cond[s] = guessed[s]
            if s.rsplit("_", 1)[-1].isdecimal():
                reps[s] = int(s.rsplit("_", 1)[1])
    col = {s: j for j, s in enumerate(samples)}

    ions: dict[tuple[str, str], list[float]] = {}
    pep_prots: dict[str, tuple[str, ...]] = {}
    above_pep = above_prot = repeated = 0
    qf = _QFilter(header, rows, ("q_value",))
    for r in rows:
        pep = r[ix["peptide"]]
        prots = tuple(p for p in r[ix["proteins"]].split(";") if p and not p.startswith(decoy))
        if not pep or not prots:
            continue
        if not qf.passes(r):
            continue
        if prot_q.get(pep, 0.0) > LONG_FDR:
            above_prot += 1
            continue
        ion = (pep, r[ix["charge"]] if "charge" in ix else "")
        if ion in ions:  # Sage writes one row per peptide ion; a second one is a damaged or concatenated file
            repeated += 1
            continue
        pep_prots[pep] = prots
        vals = ions.setdefault(ion, [0.0] * len(samples))
        for f in files:
            v = num(r[ix[f]])
            if v is not None and v > 0:
                vals[col[sample_of[f]]] += v
    above_pep = qf.dropped
    if not ions:
        raise anytable.TableError(f"{path.name}: no peptide passes q ≤ {LONG_FDR:g} in Sage's lfq.tsv"
                                  + ("; " + "; ".join(read_notes + qf.notes(path.name)) if read_notes or qf.no_value
                                     else ""))

    group = razor_groups(pep_prots)
    by_group: dict[tuple[str, ...], list[tuple[str, list[float]]]] = defaultdict(list)
    for (pep, _z), vals in ions.items():
        if any(vals):
            by_group[group[pep]].append((pep, vals))
    if not by_group:
        raise anytable.TableError(f"{path.name}: Sage's lfq.tsv has peptides at q ≤ {LONG_FDR:g}, but none with an "
                                  "intensity above 0 in any file" + ("; " + "; ".join(read_notes) if read_notes else ""))
    shared = sum(1 for pep, prots in pep_prots.items() if any(p not in group[pep] for p in prots))
    fasta = Path(str(_sage_db(settings).get("fasta") or ""))
    names = _fasta_names(fasta) if str(fasta) not in ("", ".") else {}
    method = _rollup.resolve(rollup, "median_polish")
    feats, values = [], []
    split = 0
    for g in sorted(by_group):
        fid, label, desc = _sage_group(g, names)
        mat = [[_log2(v) for v in vals] for _pep, vals in by_group[g]]
        feats.append(Feature(id=fid, label=label, description=desc,
                             peptides=len({pep for pep, _v in by_group[g]})))
        values.append(_rollup.summarise(mat, method))
        if method == "maxlfq" and len({c for c in _rollup.components(mat) if c is not None}) > 1:
            split += 1
    version = str(settings.get("version") or "")
    said = Info if prot_q else str  # without the protein q-value filter the summary is a warning
    notes = [said(f"Sage{' ' + version if version else ''} {path.name}: {len(feats):,} protein groups from "
                  f"{len(ions):,} peptide ions at peptide q ≤ {LONG_FDR:g}"
                  + (f" and protein q ≤ {LONG_FDR:g}" if prot_q else " (no results.sage.tsv beside it, so no protein "
                                                                      "q-value filter)")
                  + "; proteins grouped by razor peptides and summarised by "
                  + ("Tukey median polish" if method == "median_polish" else _rollup.describe(method)))]
    if split:
        notes.append(f"{split:,} protein group(s) have samples that share no peptide ion with the others (MaxLFQ "
                     "scales each such group on its own)")
    if above_pep or above_prot:
        notes.append(Info(f"{above_pep:,} ion(s) above the peptide q-value and {above_prot:,} above the protein "
                          "q-value were left out"))
    if repeated:
        notes.append(f"{repeated:,} row(s) repeat a peptide ion (same peptide and charge) already read; Sage writes "
                     "one row per ion, so the repeats were left out (was the file joined from two?)")
    notes += read_notes + qf.notes(path.name)
    if shared:
        notes.append(Info(f"{shared:,} peptide(s) shared between protein groups were given to the group with the most "
                          "peptides"))
    fractions = {s: len(v) for s, v in runs.items() if len(v) > 1}
    if fractions:
        notes.append(Info(f"the intensities of each sample's fractions were added ({len(fractions)} sample(s) with "
                          f"{min(fractions.values())}–{max(fractions.values())} files)"))
    if names:
        notes.append(Info(f"gene names from {fasta.name}"))
    for s in unmatched:
        notes.append(f"Run {s} did not match the manifest; inferred condition {cond[s]!r}. Check sample labels.")
    missing = sorted(set(sample_map) - matched)
    if missing:
        notes.append("Expected runs missing from Sage's lfq.tsv: " + ", ".join(missing))
    meta = {"engine": "Sage", "evidence": "peptides", "rollup": method,
            "quantity": ("median polish" if method == "median_polish" else "MaxLFQ") + " of lfq.tsv ion intensities",
            "runs": {s: list(v) for s, v in runs.items()}, "missing_runs": missing, "unmatched_runs": unmatched}
    if matched:
        meta["manifest_run"] = {s: v[0] for s, v in runs.items() if v[0] in sample_map}
    first_file = {s: next(f for f in files if sample_of[f] == s) for s in samples}
    return QuantMatrix("intensity", "protein", feats, samples, values, cond, str(path), notes=notes, exp="LFQ",
                       replicate=reps, columns=first_file, meta=meta)


# ---------------------------------------------------------------- Sage TMT --

_SAGE_TMT_META = ("filename", "scannr", "ion_injection_time")
_SAGE_KITS = (6, 10, 11, 16, 18)  # Sage's Tmt6 / Tmt10 / Tmt11 / Tmt16 / Tmt18: tmt_1 … tmt_n in kit order
_UNUSED_CHANNEL = ("", "na", "n/a", "empty", "none", "blank", "unused")


def _sage_tmt_score(path: Path) -> float:
    h = _header(path)
    return 0.96 if tuple(h[:3]) == _SAGE_TMT_META and len(h) > 3 else 0.0


def _sage_channels(cols: list[str]) -> list[str]:
    """tmt.tsv's reporter columns -> kit labels (126, 127N, …). A custom list of reporter masses (Sage's
    `User`, columns user_1 …) keeps its column names: there is no kit to name them from."""
    from ionomos.downstream.plex import channel_from_index

    idx = [re.fullmatch(r"tmt_(\d+)", c) for c in cols]
    if all(idx) and len(cols) in _SAGE_KITS:
        return [channel_from_index(int(x.group(1)) - 1, len(cols)) for x in idx]
    return list(cols)


def _sage_psms(path: Path, decoy: str) -> tuple[dict[tuple[str, str], tuple[str, str, tuple[str, ...]]], dict]:
    """results.sage.tsv -> {(filename, scannr): (peptide, charge, target proteins)} for the PSMs that count:
    targets (label 1) of rank 1 with spectrum, peptide and protein q-values <= 1%. A spectrum left with more
    than one such PSM (a chimeric search) is left out: its reporter ions belong to both peptides. Read line by
    line. Returns the PSMs and how many rows each filter left out."""
    out: dict[tuple[str, str], tuple[str, str, tuple[str, ...]]] = {}
    n = {"rows": 0, "decoy": 0, "rank": 0, "q": 0, "chimeric": 0}
    twice: set[tuple[str, str]] = set()
    with open_text(path) as fh:
        rd = text_rows(fh)
        head = next(rd, [])
        ix: dict[str, int] = {}
        for j, h in enumerate(head):
            ix.setdefault(h, j)
        need = ("peptide", "proteins", "filename", "scannr")
        if not all(c in ix for c in need):
            raise anytable.TableError(f"{path.name}: not Sage's PSM table (needs {', '.join(need)})")
        pep, prot, file, scan = (ix[c] for c in need)
        label, rank, charge = ix.get("label"), ix.get("rank"), ix.get("charge")
        qcols = [ix[c] for c in ("spectrum_q", "peptide_q", "protein_q") if c in ix]
        width = max(j for j in (pep, prot, file, scan, label, rank, charge, *qcols) if j is not None)
        for r in rd:
            if len(r) <= width:
                continue
            n["rows"] += 1
            prots = tuple(p for p in r[prot].split(";") if p and not p.startswith(decoy))
            if (label is not None and r[label].strip() == "-1") or not prots:
                n["decoy"] += 1
                continue
            if rank is not None and r[rank].strip() not in ("", "1"):
                n["rank"] += 1
                continue
            qs = [num(r[j]) for j in qcols]
            if any(q is None or q > LONG_FDR for q in qs):
                n["q"] += 1
                continue
            key = (r[file].strip(), r[scan].strip())
            if key in out:
                twice.add(key)
                continue
            out[key] = (r[pep].strip(), r[charge].strip() if charge is not None else "", prots)
    for key in twice:
        del out[key]
    n["chimeric"] = len(twice)
    return out, n


def _sage_reporters(path: Path, wanted, n_channels: int, short: list[int] | None = None
                    ) -> dict[tuple[str, str], list[float]]:
    """tmt.tsv -> {(filename, scannr): reporter intensities} for the wanted spectra only (the file has a row
    for every MS2 / MS3 spectrum, identified or not). Two rows for one spectrum (two MS3 scans of one MS2):
    the one with the larger total. short: a list to which the count of rows with fewer cells than the header (a
    cut-off file) is added."""
    out: dict[tuple[str, str], list[float]] = {}
    cut = 0
    with open_text(path) as fh:
        rd = text_rows(fh)
        next(rd, None)
        for r in rd:
            if len(r) < 3 + n_channels:
                cut += bool(any(c.strip() for c in r))
                continue
            key = (r[0].strip(), r[1].strip())
            if key not in wanted:
                continue
            vals = [max(num(x) or 0.0, 0.0) for x in r[3:3 + n_channels]]
            if key not in out or sum(vals) > sum(out[key]):
                out[key] = vals
    if short is not None:
        short.append(cut)
    return out


def _tmt_plex_name(stem: str) -> str:
    """A file's plex when no manifest names it: the lab's TMT file rule, <plex>[_TMT][_F<fraction>] (naming.py)."""
    from ionomos.naming import NamingError, parse_raw_name

    try:
        return parse_raw_name(stem + ".raw", "TMT").sample
    except NamingError:
        return stem


def _tmt_channel_names(tmt: dict | None, plex: str, labels: list[str]) -> dict[str, str]:
    """experiment.yaml's tmt: map for one plex -> {kit label: sample name} (`channels:` for every plex, or
    `plexes: {<plex>: {channels: ...}}`)."""
    from ionomos.downstream.plex import same_channel

    tmt = tmt if isinstance(tmt, dict) else {}
    spec = (tmt.get("plexes") or {}).get(plex) if tmt.get("plexes") else tmt
    chans = spec.get("channels") if isinstance(spec, dict) else None
    out: dict[str, str] = {}
    for k, v in (chans.items() if isinstance(chans, dict) else ()):
        hit = next((c for c in labels if same_channel(str(k), c) or str(k).strip().lower() == c.lower()), None)
        if hit is not None:
            out[hit] = "" if v is None else str(v).strip()
    return out


def load_sage_tmt(path: Path, sample_map: dict[str, tuple[str, int]] | None = None,
                  tmt: dict | None = None) -> QuantMatrix:
    """Sage's tmt.tsv (reporter ion intensities per spectrum) with results.sage.tsv beside it (the PSMs) ->
    protein matrix, one sample per plex and channel.

      PSMs       _sage_psms(): targets of rank 1 at spectrum, peptide and protein q <= 1%, joined to their
                 reporter ions on (filename, scannr); intensities of 0 (no reporter peak) are missing
      channels   tmt_1 … tmt_n are the kit's channels in order (plex.TMT_ORDERS)
      plexes     sample_map (file stem -> (experiment, replicate), the watcher's manifest): a file's experiment
                 is its plex; without it, _tmt_plex_name(). The files of a plex are its fractions
      proteins   razor_groups(), named as load_sage() names them
      quantity   MSstatsTMT's MedianPolish summary (_tmt_summarise): one PSM per peptide ion and file, fractions
                 combined, global median normalisation, Tukey median polish per plex. Between plexes nothing is
                 done here: plex.py's IRS does that, on the reference channel (D48)
      names      tmt: the experiment.yaml channel map; a channel it names is that sample, with the condition
                 before the first '_' (the lab's rule for FragPipe TMT), and one it calls NA / empty is left
                 out. A channel nothing names is '<plex>_<channel>' with condition 'unassigned'"""
    from ionomos.downstream.plex import UNASSIGNED
    from ionomos.downstream.quant import condition_of, match_run_stem

    path = Path(path)
    header = _header(path)
    if not any(header):
        raise anytable.TableError(f"{path.name} is empty: Sage may have stopped before writing it; run the search again")
    if tuple(header[:3]) != _SAGE_TMT_META or len(header) < 4:
        raise anytable.TableError(f"{path.name}: not Sage's tmt.tsv (needs filename, scannr, ion_injection_time "
                                  "and a column per reporter channel)")
    labels = _sage_channels(header[3:])
    results = path.parent / "results.sage.tsv"
    if not results.is_file():
        raise anytable.TableError(f"{path.name} holds reporter ions per spectrum; Sage's results.sage.tsv, which "
                                  "says which peptide each spectrum is, must be in the same folder")
    settings = _sage_settings(path.parent)
    decoy = str(_sage_db(settings).get("decoy_tag") or "rev_")
    psm, dropped = _sage_psms(results, decoy)
    short: list[int] = []
    reporters = _sage_reporters(path, psm, len(labels), short)
    quantified = {k: v for k, v in reporters.items() if any(v)}
    if not quantified:
        raise anytable.TableError(f"{path.name}: no PSM of {results.name} passes q ≤ {LONG_FDR:g} with reporter "
                                  "ions in Sage's tmt.tsv")

    # files -> plexes (the files of a plex are its fractions)
    sample_map = sample_map or {}
    order = {k: j for j, k in enumerate(sample_map)}
    by_rep = len({rep for _e, rep in sample_map.values()}) > 1  # a naming rule with replicates: each is a plex
    stems = {f: run_stem(re.sub(r"(?i)\.gz(ip)?$", "", f)) for f in {k[0] for k in quantified}}
    key_of = {f: match_run_stem(stems[f], sample_map) if sample_map else None for f in stems}
    files = sorted(stems, key=lambda f: (order.get(key_of[f], len(order)), stems[f]))
    plex_of: dict[str, str] = {}
    unmatched: list[str] = []
    for f in files:
        if key_of[f] is not None:
            exp, rep = sample_map[key_of[f]]
            plex_of[f] = f"{exp}_{rep}" if by_rep else exp
        else:
            plex_of[f] = _tmt_plex_name(stems[f])
            if sample_map:
                unmatched.append(stems[f])
    plexes = list(dict.fromkeys(plex_of[f] for f in files))
    runs = {p: [key_of[f] or stems[f] for f in files if plex_of[f] == p] for p in plexes}

    # channels -> samples
    mapped = {p: _tmt_channel_names(tmt, p, labels) for p in plexes}
    unused = {(p, c) for p in plexes for c, nm in mapped[p].items() if nm.lower() in _UNUSED_CHANNEL}
    keys = [(p, c) for p in plexes for c in labels if (p, c) not in unused]
    if not keys:
        raise anytable.TableError(f"{path.name}: experiment.yaml's tmt: map calls every channel empty")
    given = {k: mapped[k[0]].get(k[1], "") for k in keys}
    within: dict[tuple[str, str], int] = defaultdict(int)
    across: dict[str, int] = defaultdict(int)
    for k in keys:
        within[(k[0], given[k])] += 1
        across[given[k]] += 1
    name: dict[tuple[str, str], str] = {}
    for k in keys:  # the map's name, made unique: + the channel (two 'Pool' in a plex), the plex first (a shared map)
        base = given[k] or k[1]
        if given[k] and within[(k[0], given[k])] > 1:
            base = f"{base}_{k[1]}"
        if not given[k] or across[given[k]] > within[(k[0], given[k])]:
            base = f"{k[0]}_{base}"
        s, j = base, 2
        while s in name.values():
            s, j = f"{base}.{j}", j + 1
        name[k] = s
    samples = [name[k] for k in keys]
    cond = {name[k]: condition_of(given[k]) if given[k] else UNASSIGNED for k in keys}
    reps: dict[str, int] = {}
    seen: dict[str, int] = defaultdict(int)
    for k in keys:
        if given[k]:
            seen[cond[name[k]]] += 1
            reps[name[k]] = seen[cond[name[k]]]

    # PSMs -> MSstatsTMT's summary per protein group, plex and channel
    pep_prots = {psm[k][0]: psm[k][2] for k in quantified}
    group = razor_groups(pep_prots)
    fasta = Path(str(_sage_db(settings).get("fasta") or ""))
    names = _fasta_names(fasta) if str(fasta) not in ("", ".") else {}
    ident = {g: _sage_group(g, names) for g in set(group.values())}
    table: dict[tuple, dict[str, dict[str, float]]] = defaultdict(dict)
    peps: dict[str, set[str]] = defaultdict(set)
    for (f, scan), vals in quantified.items():
        pep, z, _prots = psm[(f, scan)]
        fid = ident[group[pep]][0]
        cell = {c: v for c, v in zip(labels, vals, strict=True) if v > 0 and (plex_of[f], c) not in unused}
        if cell:
            table[(stems[f], fid, f"{pep}_{z}")][scan] = cell
            peps[fid].add(pep)
    run_info = {stems[f]: (plex_of[f], "1", "1") for f in files}
    annot = {(f"{p}_1", c): (p, "1", cond[name[(p, c)]], "") for p, c in keys}
    s = _tmt_summarise(table, annot, run_info, labels, reference_norm=False)
    feats, values = [], []
    for g in sorted(ident, key=lambda g: ident[g][0]):
        fid, label, desc = ident[g]
        ab = s["abundance"].get(fid)
        if not ab:
            continue
        feats.append(Feature(id=fid, label=label, description=desc, peptides=len(peps[fid]) or None))
        values.append([ab.get((f"{p}_1", c)) for p, c in keys])
    if not feats:
        raise anytable.TableError(f"{path.name}: Sage's tmt.tsv has no usable reporter intensity for any protein")

    version = str(settings.get("version") or "")
    shared = sum(1 for pep, prots in pep_prots.items() if any(p not in group[pep] for p in prots))
    notes = [Info(f"Sage{' ' + version if version else ''} {path.name}: {len(feats):,} protein groups in "
                  f"{len(plexes)} plex(es) from {len(quantified):,} PSMs (targets of rank 1 at spectrum, peptide and "
                  f"protein q ≤ {LONG_FDR:g}); proteins grouped by razor peptides and summarised as MSstatsTMT's "
                  "MedianPolish (global median normalisation, Tukey median polish per plex; no model-based "
                  "imputation)")]
    left = [f"{dropped[k]:,} {text}" for k, text in (("decoy", "decoy"), ("rank", "of lower rank"),
                                                     ("q", "above a q-value")) if dropped[k]]
    if left:
        notes.append(Info(f"of {dropped['rows']:,} PSMs in {results.name}, left out: " + ", ".join(left)))
    if dropped["chimeric"]:
        notes.append(Info(f"{dropped['chimeric']:,} spectra with more than one passing PSM were left out (their "
                          "reporter ions belong to several peptides)"))
    blank = len(psm) - len(quantified)
    if blank:
        notes.append(f"{blank:,} passing PSM(s) had no reporter ions in {path.name} and were left out")
    if short and short[0]:
        notes.append(f"{short[0]:,} row(s) of {path.name} have fewer cells than its header and were left out: the file "
                     "may be cut off (a search or copy that did not finish)")
    if shared:
        notes.append(Info(f"{shared:,} peptide(s) shared between protein groups were given to the group with the most "
                          "peptides"))
    notes += s["notes"]
    if labels == header[3:]:
        notes.append(f"the reporter columns ({labels[0]} … {labels[-1]}) are not one of Sage's TMT kits, so the "
                     "channels keep Sage's column names")
    if unused:
        notes.append(Info(f"{len(unused)} channel(s) called NA / empty in experiment.yaml's tmt: map were left out"))
    unnamed = [name[k] for k in keys if not given[k]]
    if unnamed:
        notes.append(AsksConditions(f"{len(unnamed)} of {len(keys)} TMT channels have no name in an experiment.yaml "
                                    f"tmt: map, so they are '<plex>_<channel>' with condition '{UNASSIGNED}': give "
                                    "each its condition on the Analysis tab, with a tmt: channels map in "
                                    "experiment.yaml, or with an SDRF"))
    for x in unmatched:
        notes.append(f"Run {x} did not match the manifest; its plex was read from its name ({_tmt_plex_name(x)}).")
    missing = sorted(set(sample_map) - {k for k in key_of.values() if k})
    if missing:
        notes.append("Expected runs missing from Sage's tmt.tsv: " + ", ".join(missing))
    if names:
        notes.append(Info(f"gene names from {fasta.name}"))
    meta = {"engine": "Sage", "evidence": "peptides", "missing_runs": missing, "unmatched_runs": unmatched,
            "quantity": "median polish of tmt.tsv reporter intensities (MSstatsTMT MedianPolish)",
            "fdr": f"spectrum, peptide and protein q ≤ {LONG_FDR:g}",
            "plex": {name[k]: k[0] for k in keys}, "runs": {name[k]: list(runs[k[0]]) for k in keys}}
    if labels != header[3:]:
        meta["channel"] = {name[k]: k[1] for k in keys}
    if any(given.values()):
        meta["conditions_from"] = "experiment.yaml tmt: channel map"
    return QuantMatrix("intensity", "protein", feats, samples, values, cond, str(path), notes=notes, exp="TMT",
                       replicate=reps, columns={x: x for x in samples}, meta=meta)


# ----------------------------------------------------------------- registry --

# (engine, method key, file-name filter, scorer, loader)
ADAPTERS = [
    ("MaxQuant", "MaxQuant", lambda p: p.name == "proteinGroups.txt", _maxquant_score, load_maxquant),
    ("Sage", "Sage", lambda p: p.name == "lfq.tsv", _sage_score, load_sage),
    ("Sage", "Sage", lambda p: p.name == "tmt.tsv", _sage_tmt_score, load_sage_tmt),  # preferred to lfq.tsv
    ("Spectronaut", "Spectronaut", lambda p: p.suffix.lower() in (".tsv", ".csv", ".txt", ".xls", ".xlsx"),
     _spectronaut_score, load_spectronaut),
    ("AlphaDIA", "AlphaDIA", lambda p: p.name.lower() in ("pg.matrix.tsv", "protein_groups.tsv"),
     _alphadia_score, load_alphadia),
    ("MSstats format", "MSstats", lambda p: p.suffix.lower() in (".csv", ".tsv", ".txt", ".xlsx"), _msstats_score, load_msstats),
    ("MSstatsTMT format", "MSstatsTMT", lambda p: p.suffix.lower() in (".csv", ".tsv", ".txt", ".xlsx"), _msstats_tmt_score,
     load_msstats_tmt),
    ("Proteome Discoverer", "PD", lambda p: p.suffix.lower() in (".txt", ".tsv", ".csv", ".xlsx"), _pd_score, load_pd),
    ("DIA-NN", "DIA-NN", lambda p: _diann_pick(p), _diann_long_score, load_diann_long),
]


def _diann_pick(p: Path) -> bool:
    """DIA-NN's main report: report.tsv / report.parquet, or whatever --out named it. A .tsv is then known by its
    columns (_diann_long_score); a .parquet by the files DIA-NN writes beside it (<out>.stats.tsv or
    <out>.pg_matrix.tsv), never a spectral library (report-lib.parquet)."""
    name = p.name.lower()
    if name in ("report.tsv", "report.parquet") or name.endswith((".report.tsv", ".report.parquet")):
        return True
    if p.suffix.lower() == ".tsv":
        return not name.endswith(("_matrix.tsv", ".stats.tsv"))
    if p.suffix.lower() == ".parquet" and "lib" not in name:
        stem = p.name[: -len(".parquet")]
        return any((p.parent / f"{stem}{x}").is_file() for x in (".stats.tsv", ".pg_matrix.tsv"))
    return False
METHODS = {a[1]: a for a in ADAPTERS}


# The file names only one engine writes: an empty one (0 bytes) is still that engine's table, so the analysis can say
# the table is empty instead of finding nothing at all
_OWN_NAMES = {"report.tsv": "DIA-NN", "report.parquet": "DIA-NN", "proteingroups.txt": "MaxQuant", "lfq.tsv": "Sage",
              "tmt.tsv": "Sage", "pg.matrix.tsv": "AlphaDIA"}


def detect_all(workdir: Path, limit_bytes: int = 2 * 1024**3) -> list[Detected]:
    """Every recognised engine table under workdir, best first. An empty file with a name only one engine writes
    (_OWN_NAMES) is listed last (score 0.01): loading it says it is empty."""
    out = []
    for p in _files(workdir):
        try:
            size = p.stat().st_size
            if size > limit_bytes or p.name.startswith((".", "~$")):
                continue
        except OSError:
            continue
        if size == 0:
            own = _OWN_NAMES.get(p.name.lower())
            if own:
                out.append(Detected(METHODS[own][0], own, p, 0.01))
            continue
        for engine, method, pick, score, _load in ADAPTERS:
            if not pick(p):
                continue
            try:
                s = score(p)
            except (OSError, UnicodeError, csv.Error):
                s = 0.0
            if s > 0:
                out.append(Detected(engine, method, p, s))
    out.sort(key=lambda d: (-d.score, len(d.path.parts), str(d.path)))
    return out


def detect(workdir: Path) -> Detected | None:
    found = detect_all(workdir)
    return found[0] if found else None


ROLLUP_LOADERS = ("Sage", "MSstats", "DIA-NN", "Spectronaut")  # the loaders that take analysis.rollup (D76)


def load(method: str, workdir: Path, sample_map: dict[str, tuple[str, int]] | None = None, tmt: dict | None = None,
         rollup: str = "auto", fractionated: set[tuple[str, int]] | None = None) -> tuple[QuantMatrix | None, list[str]]:
    """Load the best table of this engine under workdir (or workdir itself when it is the table). sample_map:
    the watcher's manifest (file stem -> (condition, replicate)), for engines whose table has a column per file.
    tmt: experiment.yaml's tmt: channel map, for Sage's tmt.tsv. rollup: analysis.rollup (rollup.py, D76), for the
    tables of peptides / precursors (ROLLUP_LOADERS); for a protein table it does not apply, and a note says so.
    fractionated: the plan's samples in two or more fractions (downstream._fractionated): DIA-NN's long report has
    a run per file, and a sample's fractions are added up into it as from DIA's pg_matrix (quant.sum_fractions,
    D111, D119); Sage's lfq.tsv adds them itself, from sample_map."""
    adapter = METHODS[method]
    cands = [d for d in detect_all(workdir) if d.method == method]
    if not cands:
        return None, [f"no {adapter[0]} results found in {Path(workdir).name}/"]
    path = cands[0].path
    if method == "Sage":  # tmt.tsv when the search quantified reporter ions (it scores above lfq.tsv), else lfq.tsv
        if path.name == "tmt.tsv":
            return load_sage_tmt(path, sample_map, tmt), rollup_unused(rollup, "Sage's tmt.tsv is summarised as "
                                                                               "MSstatsTMT's MedianPolish")
        return load_sage(path, sample_map, rollup), []
    if method == "DIA-NN":
        return sum_fractions(load_diann_long(path, rollup), sample_map or {}, fractionated or set()), []
    if method in ROLLUP_LOADERS:
        return adapter[4](path, rollup), []
    return adapter[4](path), rollup_unused(rollup, f"{adapter[0]}'s {path.name} holds proteins already")


def rollup_unused(rollup: str | None, why: str) -> list[str]:
    """The note for analysis.rollup set on a table it does not apply to (D76)."""
    asked = (rollup or "auto").lower()
    return [f"analysis.rollup: {asked} was not used: {why}"] if asked != "auto" else []


# --------------------------------------------------------------- provenance --


def _first_match(path: Path, rx: str, lines: int = 400) -> str:
    try:
        with open(path, encoding="utf-8", errors="replace") as fh:
            for k, line in enumerate(fh):
                if k >= lines:
                    break
                m = re.search(rx, line)
                if m:
                    return m.group(1).strip()
    except OSError:
        pass
    return ""


def provenance(workdir: Path, method: str | None, source: str = "", meta: dict | None = None) -> dict:
    """What produced the results: engine, version (when the folder records it), the files that say so,
    which quantity was used and at which FDR. Best effort: missing pieces are left out, never guessed."""
    workdir = Path(workdir)
    meta = meta or {}
    root = workdir if workdir.is_dir() else workdir.parent
    out: dict = {"engine": meta.get("engine") or "", "version": "", "files": [], "quantity": meta.get("quantity", "")}
    files = list(_files(root, depth=4)) if root.is_dir() else []

    def rel(p: Path) -> str:
        try:
            return str(p.relative_to(root)).replace("\\", "/")
        except ValueError:
            return p.name

    fp_logs = [p for p in files if re.match(r"(?i)^log_.*\.txt$", p.name) or p.name == "fragpipe.workflow"]
    if method in ("isoDTB", "TMT", "LFQ") or (method == "DIA" and fp_logs):
        out["engine"] = "FragPipe"
        for p in fp_logs:
            v = _first_match(p, r"FragPipe (?:version|v)\s*([0-9][\w.\-]*)") or _first_match(p, r"# FragPipe \(([^)]+)\)")
            if v:
                out["version"] = v
                break
        wf = next((p for p in files if p.name == "fragpipe.workflow" or p.suffix == ".workflow"), None)
        if wf:
            out["files"].append(rel(wf))
            fasta = _first_match(wf, r"^database\.db-path=(.+)$", lines=5000)
            if fasta:
                out["fasta"] = fasta.replace("\\\\", "\\").replace("\\:", ":")
        for tool, rx in (("MSFragger", r"MSFragger(?: version|-)\s*v?([0-9][\w.\-]*)"),
                         ("IonQuant", r"IonQuant(?: version|-)\s*v?([0-9][\w.\-]*)"),
                         ("DIA-NN", r"DIA-NN\s+v?([0-9][\w.\-]*)")):
            for p in fp_logs:
                v = _first_match(p, rx, lines=3000)
                if v:
                    out.setdefault("tools", {})[tool] = v
                    break
    elif method in ("DIA", "DIA-NN"):
        out["engine"] = "DIA-NN"
        log = next((p for p in files if p.name.endswith(".log.txt") and "report" in p.name.lower()), None) or next(
            (p for p in files if p.name.endswith(".log.txt")), None)
        if log:
            out["files"].append(rel(log))
            out["version"] = _first_match(log, r"DIA-NN\s+v?([0-9][\w.\-]*)")
        if method == "DIA-NN":
            out["fdr"] = f"precursor and protein-group q ≤ {LONG_FDR:g}"
    elif method == "MaxQuant":
        par = next((p for p in files if p.name == "parameters.txt"), None)
        if par:
            out["files"].append(rel(par))
            out["version"] = _first_match(par, r"^Version\t(.+)$")
            fdr = _first_match(par, r"^Protein FDR\t(.+)$")
            if fdr:
                out["fdr"] = f"protein FDR {fdr}"
        mqpar = next((p for p in files if p.name.lower().startswith("mqpar") and p.suffix == ".xml"), None)
        if mqpar:
            out["files"].append(rel(mqpar))
            out["version"] = out["version"] or _first_match(mqpar, r"<maxQuantVersion>([^<]+)<")
    elif method == "Sage":
        out["engine"] = "Sage"
        rec = next((p for p in files if p.name == "results.json" and
                    ((p.parent / "lfq.tsv").is_file() or (p.parent / "tmt.tsv").is_file())), None)
        if rec:
            out["files"].append(rel(rec))
            settings = _sage_settings(rec.parent)
            out["version"] = str(settings.get("version") or "")
            fasta = str(_sage_db(settings).get("fasta") or "")
            if fasta:
                out["fasta"] = fasta
        out["fdr"] = meta.get("fdr") or f"peptide and protein q ≤ {LONG_FDR:g}"
    elif method == "AlphaDIA":
        cfg = next((p for p in files if p.name == "frozen_config.yaml"), None)
        if cfg:
            out["files"].append(rel(cfg))
            out["version"] = _first_match(cfg, r"^version:\s*['\"]?([^'\"\s]+)")
    elif method in ("Spectronaut", "PD", "MSstats", "MSstatsTMT"):
        out["note"] = "the export does not record the engine version"
        if method == "Spectronaut":
            out["fdr"] = f"q ≤ {LONG_FDR:g} (long report)" if "long" in (source or "") else ""
    elif method == "table":
        out["engine"] = out["engine"] or "a table"
    if source:
        out["table"] = rel(Path(source)) if root.is_dir() else Path(source).name
    return {k: v for k, v in out.items() if v not in ("", [], {}, None)}
