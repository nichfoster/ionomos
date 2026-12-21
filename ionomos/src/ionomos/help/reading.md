# Reading the report {#report}

`report.html` is one page per experiment, section by section from the top.
Every chart has **SVG** and **PNG** buttons (top right) for slides. Numbers
update live when you change the cut-offs; the TSV files next to the report
keep the saved settings.

## Overview {#report.overview}

The tiles at the top count the [features](#glossary.feature) (proteins or
sites) and samples, give a sample-quality verdict, and count the hits in each
[comparison](#glossary.comparison). Click a comparison's tile to open its
volcano plot. With three or more conditions, **Any change (F)** counts the
features that differ between any of them (limma's moderated F-test, adjusted
p, no fold-change cut-off); `f_test: off` under `analysis:` leaves it out
([How?](#faq.rerun)).

Below them: the key findings, the issues Ionomos found, any notes, and a row of
steps showing what happened to the data (loaded → contaminants removed →
filtered → imputed → tested) with how many features each step removed.

## Key findings {#report.findings}

A short summary per comparison at the current cut-offs:

- how many features go up and down,
- roughly what share of all features change in some way, estimated from the
  p-values ([π0](#glossary.pi0)),
- the strongest hits (click a name to open it),
- features seen [only in one condition](#report.onoff),
- the top pathways from the [rank-based test](#glossary.rank-test),
- how many hits rest on [imputed](#glossary.imputation) values.

**Data quality** says whether any sample was flagged, whether the
[PCA](#glossary.pca) separates the conditions or hints at a
[batch](#glossary.batch), and how the missing values behave.

## How far to trust this {#report.trust}

A short list under the key findings. Each line repeats one check of this
analysis and gives its number: samples per group, how well replicates agree,
how much is missing or [imputed](#glossary.imputation), how TMT plexes were
put on one scale, how isoDTB site ratios were used, what was tested and
found per comparison, the shape of the p-values, and the smallest change this
design can find reliably ([power](#qc.power)).

- There is no score. A line marked **check** crossed the limit of its own
  check (a group under 3 samples, a sample the scorecard fails, hits resting
  on imputed values, an unusual p-value histogram, a replicate whose site
  ratios sit off 0). Read it and decide.
- The line under the list says what Ionomos' methods were checked on: the R
  tools they port, and simulated data, not yet real lab data. Where this
  analysis used a method whose check left something out (TMT, peptides
  rolled up to proteins, isoDTB site ratios and their centring), a line in
  the list says what.
- If this experiment was compared with a reference (`ionomos compare`) or
  with known ratios (`ionomos benchmark`), the verdict is shown here with a
  link. **other settings** means it was made before the settings changed.
  A sentence beside it says when that kind of comparison has not been tried
  on real data yet.
- The same list is in `analysis.json` under `trust`.

## Issue boxes {#report.issues}

After every analysis Ionomos checks its own work. Each problem is a box:

- **Problem** (red): something is missing or broken, for example no result
  table or no volcano plot.
- **Needs your decision** (orange): the analysis ran on a guess, for example
  which condition is the control. A window on the PC asks you too.
- **Worth knowing** (grey): advice about data that may still be fine.

Each box lists the most likely causes and what to do. The Help section at the
end of the report explains each issue found in this report in more detail.

## Differential abundance: the volcano plot {#report.differential}

One point per feature. Left–right is the [log2 fold change](#glossary.log2fc)
(treatment vs control); higher up means a smaller
[p-value](#glossary.pvalue). Red points go **up** in the treatment, blue go
**down**; grey points did not pass the [cut-offs](#report.cutoffs). The two
condition names in the bottom corners say which side is which.

- **Hover** a point for its numbers; **click** it to open the
  [protein panel](#report.detail).
- The dashed lines are the cut-offs. With "adjusted" ticked, the horizontal
  line sits at the p-value where the [adjusted p](#glossary.adjp) reaches your
  threshold.
- A **triangle** (△) marks a feature measured in one group only, tested with
  imputed values.
- **Options** → [Plot](#report.plotoptions): how many names, point and name
  size, cut-off lines.
- **SVG**, **PNG**, **Export…** at the top right:
  [export the figure](#report.export).

## Cut-offs {#report.cutoffs}

A feature is a hit when **|log2FC| ≥** the fold-change cut-off **and** its p is
at or below the p cut-off. Tick **adjusted** to apply the p cut-off to the
[adjusted p](#glossary.adjp) (the default, and the safer choice).

Changing them here updates the plot, the table, the counts and the key
findings at once. It does **not** change the TSV files, the heatmap or the
enrichment, which use the saved settings; a note under the bar says so.
**Reset cut-offs** goes back to the saved values. The line under the options
always says which cut-offs are in force, and every exported figure carries
them. To change the saved values, see
[How do I re-run with other settings?](#faq.rerun)

## MA plot {#report.ma}

The **MA** button shows the same comparison as fold change (up–down) against
mean abundance (left–right). It shows whether hits sit at low abundance, where
measurements are noisier. With no replicates at all, the report shows this
plot instead of a volcano, because there are no p-values.

## Search {#report.search}

The search box (press `/` to jump to it) marks matches on every chart and
filters the table. It understands:

- a **word**: anything whose gene, ID or description contains it (`kinase`),
- a **pasted list**, from Excel or with commas or spaces: exact genes or
  accessions; the line below says which were found and which were not,
- **wildcards**: `KRT*` (any ending), `RPL?` (one character),
- a **pattern** between slashes: `/^RPL\d+$/`,
- **`desc:`** words in the description only: `desc:ubiquitin ligase`,
- **`term:`** a gene set from the enrichment: `term:apoptosis`.

Suggestions appear as you type; use the arrow keys and Enter. A search that
finds nothing says so under the box ("0 matches · not found"), and the table
is then empty rather than showing every hit. After a search: **Copy names**,
**Save as group**, **Pin all**, **Clear**.

The report works from the keyboard too: Tab reaches every control, the arrow
keys move between the QC tabs, Enter or Space sorts a table by a column, and
Escape closes a help panel or the Export dialog. Each table is one Tab stop:
the arrow keys (and Home, End, Page Up, Page Down) move between its rows, the
row's point is ringed on the chart beside it with its tooltip, and Enter
opens the row (Shift+Enter pins it). The pinned names and the "Behaves like"
names are buttons: Enter opens one, Delete unpins a pin.

## Zoom, box select and pins {#report.select}

**Zoom** (the default): drag a box on the plot to zoom in; double-click to
zoom out. **Select**: drag a box to mark every point in it (Alt-drag does the
same in Zoom mode). The marked points get a ring on every chart and fill the
table.

**Shift-click** a point or a row to pin it. Pinned features keep their label
and appear as chips under the plot; **Profile of pinned** draws their values
side by side.

## Highlight groups {#report.groups}

**Options** → Highlight groups keeps lists of genes you care about (say, your
E3 ligases) and colours them on every volcano. Type a name and the genes, or
use **Save as group** after a search. **Export .gmt** saves them as a gene-set
file; **Import .gmt / .txt** reads one.

Groups are kept in this browser, so they appear in every Ionomos report you
open on this computer. They are not saved inside the report file.

## Hit filters {#report.hitfilters}

**Options** → Hits:

- **Ignore imputation-driven hits**: a hit where at least half of one group's
  values were [imputed](#glossary.imputation) is not counted.
- **A hit needs at least N peptides**: a hit identified by fewer peptides (or
  PSMs) is not counted.

Filtered hits stay on the plot in grey with a coloured ring, so you can see
what the filter removed.

## Plot options {#report.plotoptions}

**Options** → Plot changes how the volcano is drawn, not which features are
hits:

- **Names on the plot**: how many of the most significant hits are named.
- **Point size**, **Name size**: larger for a slide, smaller for a crowded
  plot.
- **Name search matches**, **Cut-off lines**, **Mark features only in one
  condition**: each on or off.

**Reset to lab defaults** puts the cut-offs, these options and the
[hit filters](#report.hitfilters) back to how the report was made.

## Export figures {#report.export}

Each chart has **SVG**, **PNG** and **Export…** at its top right. **Export for
slides** in the top bar saves every figure, the tables as CSV and a README in
one .zip. With dose-response, time-course or liganded-site results it also
holds the six most relevant curves of each compound, each series' patterns and
its six most significant features, each compound's liganded-site plot, and a
map of which sites each compound ligands.

**Export…** sets one style for all of them: the size (a 16:9 or 4:3 slide,
half a slide, a journal column, or your own in px or mm), text size and font,
line and point size, colours (also colour-blind safe and greyscale), a white,
dark or transparent background, title, legend, and which names are drawn.
**Copy image** puts the figure on the clipboard. The style is kept in this
browser; **Save style** and **Load style** share it as a file, and **Reset to
lab defaults** goes back to the lab's style.

A figure shows the report as you set it up: comparison, cut-offs, search.
SVG keeps text as text, so it can be edited in PowerPoint, Illustrator or
Inkscape. Each file records its cut-offs, so a slide can be traced back.

## The protein panel {#report.detail}

Click a point or a row to see one feature:

- its values in every sample, per condition (a filled dot is measured, a
  hollow dot is [imputed](#glossary.imputation); the bar is the mean),
- its log2FC, [95% confidence interval](#glossary.ci) and adjusted p in every
  comparison,
- badges: *imputed*, *1 pep* (a single peptide), *only …* (on/off),
- **Behaves like**: features whose values go up and down with it across the
  samples (correlation above 0.6),
- **Copy values** (paste into Excel) and look-up links to UniProt, STRING and
  GeneCards (these open the web).

**CysARC** links one UniProt accession to its protein in a new tab.
Tick **Open CysARC** for direct lookup from volcano or MA points and
results rows (Enter or Space). Shift still pins. For overlapping points,
choose a row. Groups and missing IDs have no link. If offline, retry later.

## The results table {#report.table}

One row per feature, sorted by p. Click a column header to sort. **Significant
only** shows the hits; untick it for everything. **Download CSV** saves the
rows you see (with every sample's value). **Copy up genes** / **Copy down
genes** copy gene symbols to paste into STRING, Enrichr and similar tools.

For isoDTB sites, **Proteins** groups the sites by protein. "Most sites move"
hints that the protein amount changed rather than one site.

## Low confidence and fold change only {#report.confidence}

A comparison where a group has **one sample** is still tested (it borrows the
spread from the other groups) and is labelled **Low confidence**. Treat its
hits as leads to confirm. A group of two or more is tested normally, also
when the other group is larger (two DMSO against four of a compound): the
count under the volcano says how many samples each side had, and
[Power](#qc.power) says what that comparison can detect.

When no condition has replicates at all, nothing can estimate the noise, so
the comparison is **Fold change only**: no p-values, features ranked by fold
change, and a fold-change plot instead of a volcano. Ionomos never invents
p-values. See [What does "low confidence" mean?](#faq.low-confidence)

## p-value distribution {#report.phist}

A histogram of all p-values in the comparison. If most features don't change,
their p-values spread evenly (a flat floor); real changes add a peak near 0.
The dashed line is a perfectly flat floor; the coloured line is the floor
[π0](#glossary.pi0) estimates, so 1 − π0 is roughly the share that changes.

- **Peak at 0 over a flat floor**: healthy.
- **Flat**: little or no difference in this comparison.
- **Pile-up near 1**: often tied imputed values, or a model that overestimates
  the noise.
- **Bulge in the middle**: the model may not fit, for example an outlier
  sample or a hidden batch.

A strange shape means the p-values may not mean what they say; check the
[sample scorecard](#qc.card) and [PCA](#qc.pca).

## Compare comparisons {#report.compare}

Shown with two or more comparisons. The left chart puts one comparison's fold
change against another's for every feature:

- on the diagonal, **same direction in both**: a shared effect,
- **only one** comparison: a specific effect,
- **opposite** directions: worth a look.

The right chart (an UpSet plot) counts the hits found in exactly the
comparisons marked with a dark dot. Click a bar to mark those features on the
volcano.

## Specific targets {#report.specific}

Shown for a competition experiment: a [control](#glossary.control), a
[compound](#glossary.compound) (the probe), and the probe plus a competitor
(a [competition](#glossary.competition)). The chips at the top say which
[role](#glossary.role) each condition was given and how many samples it has.

The chart has one point per feature:

- across, **enrichment**: compound against control. Right = the probe pulls
  it down or labels it.
- up, **competed off**: compound against competition. Up = the competitor
  takes it off the probe.

The marked top-right quadrant holds the **specific targets**: enriched
against the control *and* competed off, each significant at the cut-offs of
the Differential section (they update live). **Enriched, not competed** is
what the probe binds that the competitor doesn't block: unspecific binding,
or another site. The table lists both fold changes and both adjusted
p-values; `results/specific_targets.tsv` has every feature at the saved
cut-offs.

This rule is the usual reading of a competition experiment; the lab has not
confirmed it. If a condition got the wrong role, see
[Check the roles](#issue.ROLES_UNSURE).

## Only in one condition {#report.onoff}

Features measured in at least 75% (and at least two) of one group's samples
and **never** in the other. These are often the strongest biology, and a
t-test can't see them without [imputation](#glossary.imputation). Missing can
also mean "below detection", so confirm them another way. **Mark on the
volcano** shows where they landed; the table is sorted by how complete the
group is, then by abundance.

They are counted before the missing-value filter. A filter on all samples
(for example 66%) removes a feature that only one condition has, and it is
then not tested. Such a feature is still listed here, in grey, as "removed
by the filter"; in `presence_absence.tsv` its `removed_by_filter` is
`TRUE`. See [the filter warning](#issue.FILTER_REMOVES_ONE_CONDITION).

## Heatmap {#report.heatmap}

The significant features (at the saved cut-offs) in every sample. Each row is
centred on its own mean, so red means above that feature's average and blue
below; colour is not absolute abundance. Rows are clustered so similar
patterns sit together, and the coloured strip on top shows each sample's
condition. Replicates should look alike. Click a row to open it.

## Enrichment {#report.enrichment}

Which gene sets (pathways, GO terms) stand out. Two different questions:

- **Among the hits (over-representation)**: are a set's genes more common among
  the up (or down) hits than among all measured genes? Only the hits at the
  saved cut-offs count. The bars show the adjusted p (longer is stronger) and
  "k/K" how many of the set's measured genes are hits. Click a term to mark its
  genes on the volcano.
- **All ranked (no cut-off)**: a [rank-based test](#glossary.rank-test) on
  every measured gene. It finds a pathway whose members all move a little,
  which the hit lists miss. Click a term for its barcode plot: each tick is a
  member gene, placed by its rank from most up (left) to most down (right).

Gene sets are downloaded once from the Enrichr libraries and then used offline;
your gene lists never leave the computer. See
[Enrichment](#glossary.enrichment).

## Dose-response {#report.dose}

Shown when the experiment is a titration: a control (DMSO) plus at least four
doses of a compound. Doses come from `analysis.doses` in `experiment.yaml`,
or from the condition names (`Cmpd_10nM`, `Cmpd_0p1uM`, `10 µM`). Each
feature's values, as ratios to the control, get a sigmoid curve fitted
([pEC50](#glossary.pec50), slope, top and bottom), the way CurveCurator does
it.

- **Class**: *up* / *down* are real curves (significant and a big enough
  effect), *not* is flat, *unclear* is somewhere in between. Filter the
  table by class, or type a name to find a curve.
- **Potency vs effect**: each point is a curve. Right means more potent
  (higher pEC50), up and down means a bigger effect (curve fold change).
  Click a point or a table row to draw its curve over the measured points,
  with the control at the left.
- **Relevance** combines significance and effect size; sorting by it puts
  the best curves first.
- Several compounds in one experiment each get their own curves: pick one
  under **Compound**.

A curve fitted on few points or with a wide pEC50 interval is a lead to
confirm, not a measured potency. The numbers are also in
`results/dose_response.tsv`.

## Time course {#report.time}

Shown when the conditions are time points: at least three per series, named
with their time (`Drug_0h`, `Drug_1h`, `Drug_4h`, `Drug_24h`; units `s`,
`min`, `h`, `d`) or listed under `times` in `experiment.yaml`. Conditions
sharing the rest of the name are one series. A control with no time in its
name (`DMSO`) counts as time 0.

- **Changing** features pass two cut-offs: the F-test across the time points
  ([adjusted p](#glossary.adjp)) and a large enough
  [log2 fold change](#glossary.log2fc) against the first time point. *up* and
  *down* say which way; *mixed* goes both ways at different times.
- **Trend** tests a steady rise or fall across the time points in their
  order. A feature can change (a pulse) without a trend.
- **Patterns**: the changing features grouped by the shape of their profile.
  Each small chart is the median of its group. Click one to list its
  features; click it again to clear.
- **The profile** at the right shows the clicked feature: every replicate as
  a point, the mean as a line. With a control series (for example `DMSO_0h`,
  `DMSO_4h` …) its mean is the dashed line, and **differs from** tests
  whether the feature behaves differently over time than in the control.

With up to 6 time points per series, the time points are treated as
separate groups, so no curve is assumed; with few points this is the honest
reading. From 7 time points (or with `time_model: spline`), a smooth curve
is fitted instead: a natural cubic spline in hours with 4 degrees of
freedom (`time_spline_df`). The F-test then asks whether the curve changes
at all, the log2 fold changes are the curve's change from the first time
point, and the profile draws the fitted curve on an axis in hours (the
control series' curve dashed). The trend still uses the order of the time
points. The pairwise comparisons in the volcano plot are unchanged. The
numbers are also in `results/time_course.tsv` (its `model` column says
which was used).

## Liganded sites {#report.cys}

Shown for isoDTB (cysteine site ratio) experiments. Each condition is a
compound competed against the probe, and each site has a
[competition ratio](#glossary.competition-ratio) R per replicate. A site is
[liganded](#glossary.liganded) when R reaches the threshold in enough
replicates; the rule in use (by default R ≥ 4 in at least 2 replicates) is
written above the table.

- **Tiles**: per compound, how many sites are liganded out of those measured
  in enough replicates (the liganded fraction). With several compounds, also
  how many sites only one of them hits.
- **Rank plot**: every measured site of the chosen compound, sorted by R. The
  dashed line is the threshold. Sites above it in colour are liganded; amber
  ones reach it in too few replicates (*inconsistent*).
- **Table**: one row per site, one R column per compound, shaded by how
  strongly the site is competed. *Selective* means one compound liganded the
  site and every other compound was measured as not liganding it; *shared*
  means several did; *unresolved* means the other compounds weren't measured
  well enough to say. Use **Show** to switch between liganded, inconsistent,
  selective and all sites. Click a row to see the site's replicates.
- **Proteins**: proteins with a liganded cysteine, and how many of their
  cysteines are. When most of a protein's sites are liganded, suspect a
  change in the amount of the protein, not one site.
- With a site annotation (a table downloaded from CysDB, set as
  `site_annotation` under `analysis:`), each site is marked *known liganded*,
  *known hyperreactive*, *seen before* or *new*.

The rule above the table also says which ratios the calls used: as measured,
or centred per replicate when the lab set `ratio_centre` (see
[A replicate's site ratios sit off 0](#issue.RATIO_OFFSET)). With
`protein_correction` set, `cysteine_sites.tsv` lists each site's protein ratio
from the proteome beside the call (`protein_log2_R`, `log2_R_corrected`); the
call itself stays on the site ratio.

These calls are a convention, not a statistical test: the volcano plot tests
whether a ratio differs from 1. If the ratio is the other way round in your
experiment (the treated sample carries the heavy tag), set
`liganded_direction: low`. Change the threshold with `liganded_ratio` and
`liganded_min_replicates`. Everything is also in `results/cysteine_sites.tsv`
and `results/cysteine_proteins.tsv`.

## Phosphosites, kinases and partners {#report.phos}

Shown only when the lab asked for it (all of it is off by default):

- **Phosphosites** (`phospho: true` under `analysis:`): the experiment was
  analysed per phosphosite instead of per protein, from the search's site
  table (FragPipe's `combined_site_STY_79.9663.tsv`, TMT-Integrator's
  `abundance_single-site_MD.tsv`, or DIA-NN's `report.phosphosites_90.tsv`).
  The tiles say how many sites the [localisation](#glossary.localisation)
  filter kept (by default a best localisation probability of at least 0.75),
  which residues they are on, and, for FragPipe's label-free table, how the
  probabilities are spread. TMT-Integrator and DIA-NN filter before Ionomos
  sees the table; their threshold is shown instead. Everything else in the
  report (the volcano, the table, the heatmap) is then about sites, named like
  `MAPK1 T185`. With `protein_correction`, each comparison also has a
  *protein-corrected* twin: the site's change minus its protein's change in an
  unenriched proteome.
- **Kinase activity** (`kinase_substrates:` names a kinase–substrate table the
  lab downloaded from PhosphoSitePlus): for each comparison, a
  [KSEA](#glossary.ksea) z-score per kinase. A positive z means the kinase's
  known substrates went up more than the sites overall: a sign the kinase is
  more active, not a measurement of it. Kinases need at least
  `ksea_min_substrates` (5) measured substrates; the coloured bars are those
  with an adjusted p at or below the report's p-value cut-off. Click a bar or
  a row for its substrates. The numbers are in `results/kinase_activity.tsv`.
- **Interaction partners** (`string_network:` names a STRING network the lab
  downloaded): for each comparison, the hits that are known to interact with
  other hits, with STRING's combined score. Works for proteins too, not only
  sites. The list is in `results/string_partners.tsv`.

## TMT plexes and channels {#report.tmt}

Shown for a FragPipe TMT search. Before any statistics, what the search saw
in each [plex](#glossary.plex), read from FragPipe's `psm.tsv` files:

- **Channels**: per channel a box of the reporter intensity (log2) over the
  PSMs: the box is the middle half, the whiskers 5–95 %. Grey channels are
  unused (`NA`); an outlined one is the [reference](#glossary.bridge). A named
  channel far below the others (`!`) usually means a wrong channel map or a
  lost sample. The table below gives each channel's share of PSMs with
  signal and its distance from the other channels; every number is in
  `results/tmt_qc_<plex>.tsv`.
- **Labelling**: the share of PSMs labelled on the N-terminus, of lysines
  labelled, and of PSMs fully labelled, against the limit (dashed, 95 %;
  [labelling efficiency](#glossary.labelling)). When the workflow fixes TMT
  on K, every identified K carries it, so only the N-terminus is a real
  measurement.
- **Precursor purity**: how pure the isolated precursors were
  ([purity](#glossary.purity)), with TMT-Integrator's min purity (grey dashed:
  PSMs left of it were not quantified) and the limit for a plex's median
  (0.7). Impure precursors [compress ratios](#glossary.ratio-compression).

Without `psm.tsv` (a TMT-Integrator table dropped in by hand) only the
channel names of the `tmt-report` tables are checked. What the checks find
is listed with the report's other issues, each with what to do.

## Quality control {#report.quality}

Tabs of checks on the samples and the data. Start with the **Sample
scorecard** and **PCA**: if a sample stands out or the samples don't group by
condition, the comparisons can't be taken at face value. Each tab has its own
**?** with what it shows and what to do.

## Sample scorecard {#qc.card}

Each sample against the others, using [robust z-scores](#glossary.zscore):

- **IDs**: features measured in the sample,
- **missing**: the share it lacks,
- **loading**: how much more or less material it seems to have than the
  others (normalisation corrects this),
- **r with replicates**: how well it correlates with its own replicates,
- **spread**: how far its values scatter around its group,
- **CV without it**: how much its group's [CV](#glossary.cv) drops when this
  sample is left out (groups of 4 or more).

A sample gets **warn** for one strong flag and **fail** for two (or for far
fewer identifications). **What to do**: look at it in the PCA and correlation.
If it is a technical failure (a bad injection), leave it out and re-run
([How?](#faq.leave-out)). If it is real biology, keep it.

## PCA {#qc.pca}

[PCA](#glossary.pca) squeezes each sample's thousands of values into a point,
so that samples with similar profiles sit close together. Replicates of a
condition should cluster, and the conditions should separate.

The table below the plot says how much of each component is explained by the
condition and by the replicate number ([R²](#glossary.r2)). The condition
should explain the top components. If the **replicate number** explains one
(for example, all the "_1" samples together), the replicates were probably
prepared or run together: a [batch](#glossary.batch). **Colour by replicate
number** makes that visible. A sample far from its group is worth checking in
the scorecard.

## Correlation {#qc.corr}

How similar every pair of samples is (Pearson r over the features measured in
all samples), clustered; stronger colour is a higher r. Replicates of a
condition should form strongly coloured blocks. A sample that is pale against
everyone may be a failed run; a sample that sits in another condition's block
may be swapped or mislabelled.

## Missing values {#qc.missing}

Left: every feature with a gap, one row each (blue = measured, blank =
missing), one column per sample. A column with many blanks is a sample with
fewer identifications. Right: how many features have at most a given share
missing (the dashed line is 50%).

## Missing vs intensity {#qc.mnar}

For each abundance level, the share of samples in which a feature was
measured. It decides whether the [imputation](#glossary.imputation) fits:

- If low-abundance features go missing more (the line climbs to the right),
  missing values are mostly "below detection" ([MNAR](#glossary.mnar)).
  Filling them with low values (Perseus-type, the default) is appropriate.
- If features go missing at every abundance (a flat line), low-value
  imputation invents fold changes. Try imputation **knn** or **none** for this
  experiment ([How?](#faq.rerun)) and compare the hits.

## Distributions {#qc.dist}

A box per sample of its log2 values. The medians should line up after
[normalisation](#glossary.normalisation); **before** / **after** shows its
effect. A box much lower or higher before normalisation is a loading
difference. A box with a very different shape (squashed or stretched) is a
sample that behaves differently.

## CV {#qc.cv}

For each condition, a histogram of the [coefficient of variation](#glossary.cv)
of every feature across its replicates. Lower is more reproducible; the
dashed line is the median. A condition with a clearly higher median CV has a
noisy replicate (check the scorecard).

## Mean–variance {#qc.mv}

Each feature's spread across replicates (SD, up–down) against its mean
abundance (left–right), with a running median. Noise usually rises at low
abundance; hits there need a bigger fold change to be trusted.

## Abundance rank {#qc.rank}

Every feature ranked from most to least abundant: the dynamic range of the
experiment. The current comparison's hits are coloured. Hits piled at the low
end are the ones to double-check, because low-abundance values are noisier and
more often imputed.

## Identifications {#qc.ids}

Features measured per sample: before filtering (light) and in the analysis
(solid). The dashed line is the median. A sample far below the others is
probably a failed injection ([LOW_SAMPLE](#issue.LOW_SAMPLE)).

## Imputation {#qc.imp}

Where the [imputed](#glossary.imputation) values landed (orange) compared with
the measured ones (blue). With Perseus-type imputation, the imputed values
should sit at the low end of the measured values, standing in for "too little
to detect". If they overlap the middle, the imputation doesn't fit this data
(see [Missing vs intensity](#qc.mnar)).

## Power {#qc.power}

The smallest |log2 fold change| a test would detect reliably, against the
number of replicates per group, from this experiment's own noise. The band
covers the quieter and noisier half of the features. The box above it says
what your current replicates can find, and how many replicates your fold-change
cut-off would need. Use it to plan the next experiment. See
[Power](#glossary.power).

The table under the chart takes each comparison as it is, with the samples
it has on each side. Two controls against four treated samples detect about
what 2.7 per group would: the noise is estimated from every sample of the
experiment, so the small group costs precision of its mean only. A group is
never flagged for being small.

## Search quality {#qc.psm}

What the search made of each raw file, read from FragPipe's `psm.tsv` (a
[PSM](#glossary.peptides) is one spectrum matched to a peptide). The other
tabs are about samples; this one is about the instrument and the sample
preparation. Runs of one experiment should look alike:

- **PSMs, peptides, proteins**: a run far below the others is a weak
  injection or a failed spray.
- **Mass error**: measured minus calculated precursor mass, in ppm. The
  median says how well the instrument was calibrated, and the middle half how
  much it scatters. Close to 0 and tight is good. A run is flagged at 10 ppm
  or more ([what to do](#issue.PSM_MASS_ERROR)).
- **Missed cleavage**: the share of PSMs whose peptide has a site the enzyme
  did not cut. A sample far above the others was digested less completely,
  so different peptides were measured for it. A run is flagged at 50% or
  more ([what to do](#issue.PSM_MISSED_CLEAVAGES)).
- **Charge states** (2+, 3+, …) and **length**: they shift with the spray,
  the gradient and the digestion. One run unlike the rest is worth a look.

The two limits are set wide and are not yet the lab's own, so an unflagged
run is not proof of a good one: compare the runs. For TMT, a run is a
fraction of a plex, not a sample, and fractions differ from each other. With
DIA, the tab shows DIA-NN's own summary of each run instead. Everything is
also in `results\psm_qc.tsv`. To skip it, set `psm_qc: false` under
`analysis:`.

## Run order {#qc.run}

Each sample's quality numbers in the order the samples were acquired:
identifications, missing values, the median intensity before normalisation,
and from the search the PSMs, the precursor mass error and the missed
cleavages (with DIA-NN: precursors and its MS1 mass accuracy). The coloured
strip above the chart shows which condition was run when.

- **A drift** is a steady slope over the run: a spray or column getting
  dirtier (fewer identifications, less signal), or the calibration moving
  (the mass error). It is tested within each condition, so a condition that
  really differs is not called a drift. The line is the median slope; a
  number is flagged when its trend has p below 0.01 and it changes by at
  least its limit from the first run to the last (10% for counts, 0.5 log2
  for the intensity, 5 points of missing values, 3 ppm, 5 points of missed
  cleavages) ([what to do](#issue.RUN_ORDER_DRIFT)).
- **Conditions run in blocks** (all controls, then all treated) are named
  above the chart, with the share of the run order the condition explains.
  From 60% the report warns: a drift would then look like a difference
  between the conditions ([what to do](#issue.RUN_ORDER_CONFOUNDED)).

The times come from each raw file's own header (when the instrument started
the run). Without a readable header they come from ThermoRawFileParser's
output, the time stamp Xcalibur adds to a file name, or the file's
modification time, which is approximate; the table says which. It needs six
samples with a time to test a drift. TMT channels are acquired together, so a
TMT experiment has no run order per sample.

## Methods and settings {#report.methods}

A paragraph describing the analysis, ready to paste into a notebook or a
methods section, with the citations. **Settings used** lists every choice
(test, comparisons, cut-offs, filters, normalisation, imputation, samples left
out, conditions changed). The same values are in `results\analysis.json`.

## Data source {#report.source}

Where the numbers came from: the search engine and its version, the tools it
ran, the result table Ionomos read, which quantity column, the FDR filter, the
FASTA and the parameter files. Keep it with the report: it is the audit trail
for anyone who re-checks the analysis. For a table of peptides or precursors
(Sage, the MSstats format, a DIA-NN or Spectronaut long report), **Quantity**
also says how they were combined into proteins: median polish, MaxLFQ, or the
engine's own protein quantity ([Which one?](#faq.rollup)).

## The SDRF sample sheet {#report.sdrf}

`results\sdrf.tsv` describes each raw file and its sample in
[SDRF-Proteomics](#glossary.sdrf), the sample sheet PRIDE asks for when you
deposit data. Ionomos fills in what it can read (files, conditions,
replicates, fractions, labels, organism, enzyme, modifications). The report
names the columns it could not know, such as the instrument or cell type. Fill
them in before depositing, or set them once for the lab (`analysis.sdrf` in
the settings).

## Cross-check in FragPipe-Analyst {#report.fpa}

`results\fragpipe-analyst\` holds `experiment_annotation.tsv`, so the same
table can be uploaded to FragPipe-Analyst, and `reproduce_in_R.R`, which
repeats this analysis in FragPipeAnalystR. Ionomos's statistics are a port of
FragPipe-Analyst and are checked against it. See
[How do I open it in FragPipe-Analyst?](#faq.fpa)

## Files {#report.files}

Every file the analysis wrote, next to the report in `results\`:

- `<comparison>_differential.tsv`: every feature with log2FC, confidence
  interval, p, adjusted p and up/down,
- a table with all comparisons side by side,
- `volcano_<comparison>.svg`: the static plot, for viewing without the report,
- `figures\`: figures for slides, when the lab switched them on or someone
  ran `ionomos export` ([Export figures](#report.export) makes them here),
- `enrichment.tsv`, `gene_set_ranks.tsv`, `sample_qc.tsv`,
  `presence_absence.tsv`, `psm_qc.tsv`, `analysis.json`, `sdrf.tsv`.

## Link, print and theme {#report.link}

The view (comparison, cut-offs, search, the open protein) is kept in the
address, so **Link** copies a link that reopens it. The link works for anyone
who opens the same report file. **Print** gives a clean page without the
buttons (or save it as PDF). **◐** switches between light and dark.
