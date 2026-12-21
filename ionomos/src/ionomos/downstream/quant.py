"""
QuantMatrix: one shape for every method's result table, so statistics, plots and
reports are written once.

    features x samples of log2 values (None = missing), plus sample -> condition.
    kind "intensity": log2 abundances; conditions are compared with each other.
    kind "ratio":     log2 ratios (isoDTB heavy/light); each condition is tested against 0.

Loaders (all tolerant of column order and extra columns):
    from_isodtb_sites(<prefix>_sites.tsv)              site level, ratio
    from_pg_matrix(DIA-NN *pg_matrix.tsv, samples)     protein level, intensity
    from_combined_protein(FragPipe combined_protein.tsv)  protein level, intensity (DDA label-free)
    from_tmt_abundance(tmt-report/abundance_*_MD.tsv)  gene/protein level, intensity (already log2); TMT_TABLES:
                                                       _GN, _None and ratio_* when _MD is absent (D91)
"""
from __future__ import annotations

import math
import re
from dataclasses import dataclass, field
from pathlib import Path, PureWindowsPath

from ionomos.downstream.tables import NA_STRINGS, num, read_tsv

RAW_EXTS = (".raw", ".mzml", ".mzxml", ".d", ".dia", ".wiff", ".mgf")


class Info(str):
    """A note that only says what was read or done as planned (the quantity, the table kind, how many sites passed
    the localisation filter, fractions added up): the report and analysis.json list it with the other notes, but it
    is not a warning, so it never becomes the job's reason or run.warnings (postprocess.job_warnings, #182). A plain
    str note is a warning. It stays an Info in lists and their copies; an f-string around it is a plain str again."""

    __slots__ = ()


def is_info(note) -> bool:
    return isinstance(note, Info)


class AsksConditions(str):
    """A note asking for the conditions of samples a loader could only call 'unassigned' (MaxQuant's numbered TMT
    channels, the channels of Sage's tmt.tsv no tmt: map names). A warning while it is true; dropped once an SDRF or
    analysis.sample_conditions gives each such sample its condition (sdrfdesign.answered, D118). Kept like Info."""

    __slots__ = ()


@dataclass
class Feature:
    id: str
    label: str
    description: str = ""
    peptides: int | None = None  # peptide (DIA-NN, FragPipe) or PSM (TMT-Integrator) evidence, when the table has it
    # Additional source evidence for protein links only. Empty explicitly rules out a mapping, None uses the ID.
    protein_id: str | None = None


@dataclass
class QuantMatrix:
    kind: str  # "intensity" | "ratio"
    level: str  # "protein" | "gene" | "site"
    features: list[Feature]
    samples: list[str]
    values: list[list[float | None]]  # [feature][sample], log2
    condition: dict[str, str]
    source: str = ""
    notes: list[str] = field(default_factory=list)
    exp: str = ""  # "LFQ" | "DIA" | "TMT" | "isoDTB" (FragPipe-Analyst's data type; picks the default imputation)
    replicate: dict[str, int] = field(default_factory=dict)  # sample -> replicate number, when known
    columns: dict[str, str] = field(default_factory=dict)  # sample -> its column in the source table
    meta: dict = field(default_factory=dict)  # loader findings for the doctor (missing_runs, unmatched_runs, ...)

    @property
    def conditions(self) -> list[str]:
        seen = []
        for s in self.samples:
            c = self.condition[s]
            if c not in seen:
                seen.append(c)
        return seen

    def column(self, sample: str) -> list[float | None]:
        j = self.samples.index(sample)
        return [row[j] for row in self.values]

    def samples_of(self, cond: str) -> list[str]:
        return [s for s in self.samples if self.condition[s] == cond]


def _count(v: str | None) -> int | None:
    """A peptide / PSM count cell ('3', '3.0'); None when blank or not a number."""
    x = num(v)
    return int(x) if x is not None and x >= 0 and x == int(x) else None


def _log2(v: float | None) -> float | None:
    return math.log2(v) if v is not None and v > 0 else None


def condition_of(sample: str) -> str:
    """'DMSO_3' -> 'DMSO'; 'Drug-A_1_126' -> 'Drug-A' (the lab's R rule: text before the first '_'),
    'x' -> 'x'."""
    return re.match(r"^[^_]+", sample).group(0) if sample else sample


def run_stem(col: str) -> str:
    """'C:\\\\data\\\\DMSO_1.raw' or '/x/DMSO_1.mzML' -> 'DMSO_1'."""
    name = PureWindowsPath(col).name if ("\\" in col or ":" in col[:3]) else Path(col).name
    low = name.lower()
    for ext in RAW_EXTS:
        if low.endswith(ext):
            return name[: -len(ext)]
    return name


def match_run_stem(stem: str, keys) -> str | None:
    """The key (a raw-file stem) a quant-table run belongs to: the exact stem first, then without FragPipe's
    _calibrated / _uncalibrated conversion suffix, then ignoring an Xcalibur acquisition stamp (only when that
    leaves exactly one candidate). None when nothing matches. Used for the manifest and for SDRF data files."""
    from ionomos.naming import strip_acq_stamp

    candidates = [stem, re.sub(r"_(?:uncalibrated|calibrated)$", "", stem, flags=re.IGNORECASE)]
    for candidate in candidates:  # preserve exact identity first; only then remove known conversion suffixes
        if candidate in keys:
            return candidate
    canonical = strip_acq_stamp(candidates[-1])
    hits = [key for key in keys if strip_acq_stamp(key) == canonical]
    return hits[0] if len(hits) == 1 else None


# ---------------------------------------------------------------- isoDTB --


def from_isodtb_sites(path: Path) -> QuantMatrix:
    header, rows = read_tsv(path)
    cols = [h for h in header if re.match(r"^Mean_(.+)_(\d+) Log2 Ratio HL$", h)]
    samples = [re.match(r"^Mean_(.+ ?)Log2 Ratio HL$", c).group(1).strip() for c in cols]
    prefix = re.match(r"^Mean_(.+)_\d+ Log2 Ratio HL$", cols[0]).group(1) if cols else Path(path).stem
    feats, vals = [], []
    for r in rows:
        residue = r.get("ModifiedResidue", "")
        pos = r.get("ResiduePositionInProtein", "")
        pos = pos[:-2] if pos.endswith(".0") else pos
        name = r.get("Gene") if r.get("Gene") not in (None, "", "NA") else (r.get("Entry Name") or r.get("Protein", ""))
        feats.append(Feature(id=f"{r.get('Protein', '')}|{residue}{pos}", label=f"{name} {residue}{pos}",
                             protein_id=r.get("Protein ID") or None,
                             description=r.get("Protein Description", "") if r.get("Protein Description") != "NA" else ""))
        vals.append([num(r.get(c)) for c in cols])
    rep = {s: int(s.rsplit("_", 1)[1]) for s in samples if s.rsplit("_", 1)[-1].isdecimal()}
    return QuantMatrix("ratio", "site", feats, samples, vals, {s: prefix for s in samples}, str(path),
                       exp="isoDTB", replicate=rep)


# ------------------------------------------------------------------- DIA --

_PG_META = {"Protein.Group", "Protein.Ids", "Protein.Names", "Genes", "First.Protein.Description",
            "N.Sequences", "N.Proteotypic.Sequences"}


def from_pg_matrix(path: Path, sample_map: dict[str, tuple[str, int]] | None = None) -> QuantMatrix:
    """DIA-NN protein-group matrix. sample_map: run file stem -> (condition, replicate), from the manifest."""
    header, rows = read_tsv(path)
    sample_map = sample_map or {}
    probe = rows[:300]
    notes = []
    matched = set()

    def match_run(stem):
        return match_run_stem(stem, sample_map)

    def numeric(h: str, strict: bool = True) -> bool:
        """A run column holds numbers (or blanks); annotation columns hold text. Not strict: mostly
        numbers — a few junk cells mustn't silently drop a whole run (they become missing, with a note)."""
        vals = [r.get(h, "") for r in probe if r.get(h, "").strip() not in NA_STRINGS]
        ok = sum(num(v) is not None for v in vals)
        return ok == len(vals) if strict else ok >= 0.9 * len(vals)  # an all-blank run is still a run

    runs = [h for h in header if h not in _PG_META and (match_run(run_stem(h)) is not None or numeric(h, strict=False))]
    if len(set(runs)) < len(runs):  # read_tsv keeps one column per name: a repeat would read that column twice
        twice = list(dict.fromkeys(h for h in runs if runs.count(h) > 1))
        runs = list(dict.fromkeys(runs))
        notes.append("the table has more than one column named " + ", ".join(run_stem(h) for h in twice[:6]) +
                     ("…" if len(twice) > 6 else "") + "; only one of each could be read, so the repeats were left "
                     "out. Give each run its own name")
    samples, cond, reps, colmap = [], {}, {}, {}
    run_of: dict[str, str] = {}  # sample -> the manifest run (file stem) it was matched to
    unmatched: list[str] = []
    for h in runs:
        stem = run_stem(h)
        key = match_run(stem)
        if key is not None:
            matched.add(key)
            c, rep = sample_map[key]
            if not numeric(h):
                notes.append(f"Run {stem}: nonnumeric quantities were treated as missing")
            s = f"{c}_{rep}"
            reps[s] = int(rep)
        else:
            clean = re.sub(r"_(?:uncalibrated|calibrated)$", "", stem, flags=re.IGNORECASE)
            s, c = stem, _dia_condition(clean)
            if not numeric(h):
                notes.append(f"Run {stem}: nonnumeric quantities were treated as missing")
            if sample_map:
                notes.append(f"Run {stem} did not match the manifest; inferred condition {c!r}. Check sample labels.")
                unmatched.append(stem)
        base, k = s, 2
        while s in cond:  # two runs of one sample (technical reps): keep both
            s, k = f"{base}.{k}", k + 1
        samples.append(s)
        cond[s] = c
        colmap[s] = h
        if key is not None:
            run_of[s] = key
    feats, vals = [], []
    for r in rows:
        genes = r.get("Genes") or ""
        gid = r.get("Protein.Group") or r.get("Protein.Ids") or ""
        feats.append(Feature(id=gid, label=genes.split(";")[0] or (r.get("Protein.Names") or gid).split(";")[0],
                             description=r.get("First.Protein.Description", ""), protein_id=r.get("Protein.Ids") or None,
                             peptides=_count(r.get("N.Sequences"))))
        vals.append([_log2(num(r.get(h))) for h in runs])
    missing = sorted(set(sample_map) - matched)
    if missing:
        notes.append("Expected runs missing from the DIA protein matrix: " + ", ".join(missing) +
                     ". Check the original pg_matrix.tsv and DIA-NN logs before interpreting comparisons.")
    for s in samples:
        if s not in reps and s.rsplit("_", 1)[-1].isdecimal():
            reps[s] = int(s.rsplit("_", 1)[1])
    return QuantMatrix("intensity", "protein", feats, samples, vals, cond, str(path), notes=notes, exp="DIA",
                       replicate=reps, columns=colmap, meta={"missing_runs": missing, "unmatched_runs": unmatched,
                                                             "evidence": "peptides", "manifest_run": run_of})


def sum_fractions(m: QuantMatrix, sample_map: dict[str, tuple[str, int]],
                  fractionated: set[tuple[str, int]]) -> QuantMatrix:
    """The runs of a matrix that are fractions of one sample (its experiment + bioreplicate is in fractionated,
    from the manifest's plan) -> one column, their intensities added, as Sage's lfq.tsv (engines.load_sage) and
    isoDTB / TMT fractions are (#180). A run the manifest doesn't name, or one of a sample without fractions, is
    left as it is (two runs of such a sample stay two, and the doctor asks). m itself when nothing is summed.
    A summed sample is the manifest's: its name, condition and replicate come from there, so a reader that named
    its runs by file (DIA-NN's long report, engines.load) gets the same samples as from_pg_matrix (D119)."""
    if m.kind != "intensity" or not fractionated or not sample_map:
        return m
    groups: dict[str, list[int]] = {}
    keys: dict[str, list[str]] = {}
    fractions: set[str] = set()
    for j, s in enumerate(m.samples):
        key = match_run_stem(run_stem(m.columns.get(s, s)), sample_map)
        frac = key is not None and (str(sample_map[key][0]), int(sample_map[key][1])) in fractionated
        name = f"{sample_map[key][0]}_{sample_map[key][1]}" if frac else s
        if name in groups and not (frac and name in fractions):  # a name that isn't one sample's fractions: as read
            return m
        if frac:
            fractions.add(name)
        groups.setdefault(name, []).append(j)
        keys.setdefault(name, []).append(key if key is not None else run_stem(m.columns.get(s, s)))
    summed = {name: idx for name, idx in groups.items() if len(idx) > 1}
    if not summed:
        return m
    samples = list(groups)
    first = {name: m.samples[idx[0]] for name, idx in groups.items()}
    values = []
    for row in m.values:
        out = []
        for idx in groups.values():
            got = [2.0 ** row[j] for j in idx if row[j] is not None]
            out.append(math.log2(sum(got)) if got else None)
        values.append(out)
    condition = {name: m.condition[first[name]] for name in samples}
    replicate = {name: m.replicate[first[name]] for name in samples if first[name] in m.replicate}
    for name in summed:
        key = keys[name][0]
        condition[name] = str(sample_map[key][0])
        replicate[name] = int(sample_map[key][1])
    columns = {name: m.columns[first[name]] for name in samples if first[name] in m.columns}
    meta = dict(m.meta)
    if "manifest_run" in meta:
        meta["manifest_run"] = {name: keys[name][0] for name in samples if keys[name][0] in sample_map}
    meta["runs"] = {name: list(keys[name]) for name in samples}
    meta["fractions"] = {name: list(keys[name]) for name in summed}
    n = [len(idx) for idx in summed.values()]
    notes = [*m.notes, Info(f"the intensities of each sample's fractions were added ({len(summed)} sample(s) with "
                            f"{min(n)}–{max(n)} runs; fractions from the manifest / experiment.yaml)")]
    return QuantMatrix(m.kind, m.level, m.features, samples, values, condition, m.source, notes=notes, exp=m.exp,
                       replicate=replicate, columns=columns, meta=meta)


def _dia_condition(stem: str) -> str:
    from ionomos.naming import NamingError, parse_raw_name

    try:
        return parse_raw_name(stem + ".raw", "DIA").sample
    except NamingError:
        m = re.match(r"^(.*?)[_-]?\d+$", stem)
        return m.group(1) if m and m.group(1) else stem


# --------------------------------------------------------- DDA label-free --


def from_combined_protein(path: Path) -> QuantMatrix:
    header, rows = read_tsv(path)
    maxlfq = [h for h in header if h.endswith(" MaxLFQ Intensity")]
    cols = maxlfq or [h for h in header if h.endswith(" Intensity") and not h.startswith(("Unique", "Total", "Razor"))]
    suffix = " MaxLFQ Intensity" if maxlfq else " Intensity"
    samples = [c[: -len(suffix)] for c in cols]
    cond = {s: (re.match(r"^(.*)_\d+$", s).group(1) if re.match(r"^(.*)_\d+$", s) else s) for s in samples}
    peps = next((h for h in ("Combined Total Peptides", "Total Peptides", "Combined Peptides") if h in header), None)
    feats = [Feature(id=r.get("Protein ID") or r.get("Protein", ""), label=r.get("Gene") or r.get("Entry Name") or "",
                     description=r.get("Description") or r.get("Protein Description") or "",
                     protein_id=r.get("Protein") or None, peptides=_count(r.get(peps)) if peps else None) for r in rows]
    vals = [[_log2(num(r.get(c))) for c in cols] for r in rows]
    reps = {x: int(x.rsplit("_", 1)[1]) for x in samples if x.rsplit("_", 1)[-1].isdecimal()}
    return QuantMatrix("intensity", "protein", feats, samples, vals, cond, str(path),
                       notes=[Info(f"quantity: {suffix.strip()}")], exp="LFQ", replicate=reps,
                       columns=dict(zip(samples, cols, strict=True)), meta={"evidence": "peptides"} if peps else {})


# ------------------------------------------------------------------- TMT --

_TMT_META = {"Index", "Gene", "NumberPSM", "ProteinID", "Protein ID", "MaxPepProb", "ReferenceIntensity", "Peptide",
             "Start", "End", "Protein"}


# TMT-Integrator's tables, in the order they are read (D91): the gene and protein abundances, median centred (MD,
# the lab's), then with variance scaling (GN) or not normalised (None), then the ratio tables of the same levels, then
# anything else it wrote. Peptide and site tables come last: the protein analysis does not want them first (sites go
# through analysis.phospho, phospho.py). FragPipe's output guide: [abundance|ratio]_[level]_[normalisation].tsv
TMT_TABLES = ("abundance_gene_MD.tsv", "abundance_protein_MD.tsv", "abundance_gene_GN.tsv", "abundance_protein_GN.tsv",
              "abundance_gene_None.tsv", "abundance_protein_None.tsv", "ratio_gene_MD.tsv", "ratio_protein_MD.tsv",
              "ratio_gene_*.tsv", "ratio_protein_*.tsv", "abundance_gene_*.tsv", "abundance_protein_*.tsv",
              "abundance_*_MD.tsv", "abundance_*.tsv", "ratio_*.tsv")


def tmt_table_note(path: Path) -> str:
    """What reading this TMT-Integrator table means (an Info: the table kind read), '' for the lab's own
    (abundance_gene_MD / protein_MD)."""
    note = _tmt_table_note(Path(path).name)
    return Info(note) if note else ""


def _tmt_table_note(n: str) -> str:
    if n.startswith("ratio_"):
        return (f"read {n}: TMT-Integrator's log2 ratios to the reference (no abundance table was found); the "
                "comparisons are the same, without the reference intensity added back")
    if n.endswith("_None.tsv"):
        return (f"read {n}: TMT-Integrator did not normalise these (None); Ionomos' own normalisation "
                "(analysis.normalize) is the only one")
    if n.endswith("_GN.tsv"):
        return f"read {n}: TMT-Integrator median-centred and variance-scaled these (GN)"
    if not n.endswith("_MD.tsv"):
        return f"read {n}: TMT-Integrator was not set to median centring (MD), so its own normalisation is kept"
    if not n.startswith(("abundance_gene_", "abundance_protein_")):
        return f"read {n}: no gene or protein table was found, so this level is analysed"
    return ""


def from_tmt_abundance(path: Path, annotation: list[dict] | None = None) -> QuantMatrix:
    """TMT-Integrator abundance or ratio table (values are already log2 ratios to the reference; an abundance adds
    the reference intensity back). Any of TMT_TABLES: Index, NumberPSM, ProteinID | Gene, MaxPepProb,
    ReferenceIntensity, then a column per sample."""
    header, rows = read_tsv(path)
    by_sample = {a["sample"]: a for a in annotation or []}
    start = header.index("ReferenceIntensity") + 1 if "ReferenceIntensity" in header else 0
    cols = [h for h in header[start:] if h not in _TMT_META]
    cols = [c for c in cols if sum(num(r.get(c)) is not None for r in rows[:200]) > 0] or cols
    cond = {c: (by_sample[c]["condition"] if c in by_sample else condition_of(c)) for c in cols}
    # the gene tables: Index is the gene, ProteinID the accession; the protein tables: Index is the accession and
    # Gene the gene, which is the label (the volcano's names, enrichment by gene symbol)
    feats = [Feature(id=r.get("Index") or r.get("ProteinID", ""), label=r.get("Gene") or r.get("Index") or "",
                     description=r.get("ProteinID", ""), peptides=_count(r.get("NumberPSM")),
                     protein_id=r.get("ProteinID") or None) for r in rows]
    vals = [[num(r.get(c)) for c in cols] for r in rows]
    reps = {}
    for c in cols:
        a = by_sample.get(c) or {}
        r = a.get("replicate") or (c.split("_")[1] if len(c.split("_")) > 2 else "")
        if str(r).isdecimal():
            reps[c] = int(r)
    # ratio_to_reference: TMT-Integrator already put every plex on its reference (or virtual reference) channel,
    # so the plex normalisation (plex.py, IRS) must not be applied a second time
    return QuantMatrix("intensity", "gene" if "gene" in Path(path).name else "protein", feats, cols, vals, cond,
                       str(path), notes=[Info("TMT-Integrator values are log2 ratios to the reference channel")],
                       exp="TMT", replicate=reps, columns={c: c for c in cols},
                       meta={"evidence": "PSMs", "ratio_to_reference": "TMT-Integrator"})
