"""Protein deep links come from the feature in the processed matrix, never from a search hit."""
import pytest

from ionomos import demo, postprocess
from ionomos.downstream import anytable, atlasctx, engines, phospho, quant, report
from ionomos.downstream.analysis import Settings


@pytest.mark.parametrize("raw,expected", [
    (" P04406 ", "P04406"), ("sp|P04406|G3P_HUMAN|C152", "P04406"), ("P04406|C152", "P04406"),
    ("Q06187_C481", "Q06187"), ("tr|A0A087WUL8|A0A087WUL8_HUMAN", "A0A087WUL8"),
    ("sp|P04406-2|G3P_HUMAN|C152", "P04406-2"), ("p00533", "P00533"),
    ("", None), ("GAPDH", None), ("P04406;P00533", None), ("P04406,unknown", None),
    ("rev_sp|P04406|G3P_HUMAN", None), ("sp|P04406|G3P_HUMAN;sp|P00533|EGFR_HUMAN|C152", None),
    ("P04406|P60709", None), ("P04406_Q12345", None),
    ("P04406-0", None), ("P04406-2;P04406", None), ("<a href='P04406'>", None),
    ("P04406?iso=P00533", None), ("P04406/../../", None), ("A01234", None),
])
def test_accession(raw, expected):
    assert atlasctx.protein_accession(raw) == expected


def links(m, **ctx):
    return report.payload(ctx, m, None, [], [], [], Settings(), {}, [])["f"].get("cysarc")


def test_sources_and_group_conflicts(tmp_path):
    path = tmp_path / "report.pg_matrix.tsv"
    path.write_text("Protein.Group\tProtein.Ids\tGenes\tA_1\n"
                    "P04406\tP04406\tP00533\t10\nP00533\tP00533;P04406\tEGFR\t20\n"
                    "P60709\tP00533\tACTB\t30\nP00533;P04406\tP04406\tEGFR\t40\n")
    m = quant.from_pg_matrix(path)
    assert links(m) == ["P04406", None, None, None]
    assert links(m, simulated=True) is None
    path = tmp_path / "abundance_gene_MD.tsv"
    path.write_text("Index\tProteinID\tReferenceIntensity\tA_1\n"
                    "P00533\tP04406\t1\t2\nACTB\tP60709;P00533\t1\t2\n")
    assert links(quant.from_tmt_abundance(path)) == ["P04406", None]


def test_ambiguous_site_not_reduced_to_first_protein(tmp_path):
    path = tmp_path / "sites.tsv"
    path.write_text("Protein\tResidue\tSite\tA_1\nP04406;P00533\tS\t12\t1\nP04406\tS\t12\t1\n")
    m = phospho._load_diann(path, Settings(), None)
    assert m.features[0].id == m.features[1].id == "P04406|S12"
    assert links(m) == [None, "P04406"]


@pytest.mark.parametrize("column", ["Gene", "Sequence", "Sample", "Protein ID"])
def test_arbitrary_table_id_origin(tmp_path, column):
    path = tmp_path / "results.tsv"
    path.write_text(f"{column}\tlog2FC\tpvalue\nP04406\t2\t0.001\n")
    assert links(anytable.load(path)) == (["P04406"] if column == "Protein ID" else [None])


def test_demo_accessions_are_invented(tmp_path):
    (tmp_path / "experiment.yaml").write_text(demo.EXPERIMENT_YAML)
    assert postprocess.prepare(tmp_path, None)["context"]["simulated"]


def test_dia_precursors_must_agree(tmp_path):
    path = tmp_path / "report.tsv"
    path.write_text("Run\tProtein.Group\tProtein.Ids\tPG.MaxLFQ\n"
                    "A\tP04406\tP04406\t5\nA\tP04406\tP00533\t5\nB\tP04406\tP04406\t7\n")
    assert links(engines.load_diann_long(path)) == [None]


def test_isodtb_site_and_protein_id_must_agree(tmp_path):
    path = tmp_path / "sites.tsv"
    path.write_text("Protein\tProtein ID\tModifiedResidue\tResiduePositionInProtein\tMean_A_1 Log2 Ratio HL\n"
                    "sp|P04406|G3P_HUMAN\tP04406\tC\t152\t2\n"
                    "sp|P04406|G3P_HUMAN\tP00533\tC\t152\t2\n")
    assert links(quant.from_isodtb_sites(path)) == ["P04406", None]


def test_conflicting_accession_columns_do_not_override_the_feature(tmp_path):
    path = tmp_path / "results.tsv"
    path.write_text("Protein ID\tAccession\tlog2FC\tpvalue\n"
                    "P04406\tP00533\t2\t0.001\nsp|P00533|EGFR_HUMAN\tP00533\t1\t0.1\n")
    m = anytable.load(path)
    assert m.features[0].id == "P04406"
    assert links(m) == [None, "P00533"]
