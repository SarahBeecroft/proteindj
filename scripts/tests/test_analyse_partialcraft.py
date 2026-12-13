"""Tier A unit tests for analyse_partialcraft.py."""
import numpy as np
from Bio.PDB import Atom, Chain, Model, PDBIO, Residue, Structure

from analyse_partialcraft import (
    build_inpaint_seq, interface_indices, locate_segments, parse_ranges,
)


class TestParseRanges:
    def test_range_and_single_position(self):
        assert parse_ranges('5-20,45') == [(5, 20), (45, 45)]

    def test_chain_prefix_is_dropped(self):
        assert parse_ranges('B5-20,B45') == [(5, 20), (45, 45)]

    def test_spaces_are_tolerated(self):
        assert parse_ranges(' 5-20 , 45-60 ') == [(5, 20), (45, 60)]

    def test_empty_spec_returns_empty(self):
        assert parse_ranges(None) == []
        assert parse_ranges('') == []

    def test_descending_spec_is_sorted(self):
        # locate_segments scans the design binder N to C and never looks back, so an
        # unsorted spec would leave its earlier segments unfindable and unmasked.
        assert parse_ranges('45-60,5-20') == [(5, 20), (45, 60)]


class TestBuildInpaintSeq:
    def test_motif_is_always_fixed_and_target_is_fixed(self):
        assert build_inpaint_seq(6, 2, [(1, 3)]) == [False, True, True, False, False, False, True, True]

    def test_interface_residues_are_fixed_on_top_of_the_motif(self):
        assert build_inpaint_seq(6, 1, [(0, 1)], [4, 5]) == [True, False, False, False, True, True, True]

    def test_out_of_range_interface_index_is_ignored(self):
        assert build_inpaint_seq(3, 0, [], [7]) == [False, False, False]


class TestInterfaceIndices:
    def _design(self, tmp_path):
        # Target A (1-2), binder B numbered from 10 with a gap: 10, 11, 13
        structure = Structure.Structure("d")
        model = Model.Model(0)
        structure.add(model)
        for chain_id, numbers in (("A", [1, 2]), ("B", [10, 11, 13])):
            chain = Chain.Chain(chain_id)
            for n in numbers:
                res = Residue.Residue((" ", n, " "), "ALA", " ")
                res.add(Atom.Atom("CA", [float(n), 0.0, 0.0], 1.0, 1.0, " ", " CA ", n, "C"))
                chain.add(res)
            model.add(chain)
        path = tmp_path / "design.pdb"
        io = PDBIO()
        io.set_structure(structure)
        io.save(str(path))
        return path

    def test_maps_pdb_numbering_to_binder_index(self, tmp_path):
        assert interface_indices(self._design(tmp_path), "B", "B11,B13") == [1, 2]

    def test_other_chains_and_missing_residues_are_skipped(self, tmp_path):
        assert interface_indices(self._design(tmp_path), "B", "A1,B10,B99") == [0]

    def test_empty_interface_returns_empty(self, tmp_path):
        assert interface_indices(self._design(tmp_path), "B", None) == []


def _chain_of_ca_residues(chain_id, residues):
    """A Bio.PDB Chain with one CA-only residue per (resname, coord)."""
    chain = Chain.Chain(chain_id)
    for i, (resname, coord) in enumerate(residues, start=1):
        res = Residue.Residue((" ", i, " "), resname, " ")
        res.add(Atom.Atom("CA", coord, 1.0, 1.0, " ", " CA ", i, "C"))
        chain.add(res)
    return chain


class TestLocateSegments:
    # Shared by the input structure (for `segments`' target-frame pairing) and the
    # design: same sequence and coordinates on both sides, so target_frame's rotation
    # and translation are both identity and `want` below is the input motif unchanged.
    _TARGET_RESIDUES = [("ALA", [0.0, 0.0, 0.0]), ("GLY", [1.0, 0.0, 0.0]), ("SER", [2.0, 0.0, 0.0])]

    def test_motif_is_masked_even_when_backbone_rmsd_exceeds_tolerance(self, tmp_path):
        # motifscaff_spec names these positions explicitly, so they must be held through
        # downstream sequence design regardless of how well PartialCraft reproduced their
        # backbone -- a design can be published unprotected otherwise (#partialcraft motif
        # fidelity gap).
        input_target = list(_chain_of_ca_residues("A", self._TARGET_RESIDUES))
        input_motif_coords = np.array([[10.0, 0.0, 0.0], [11.0, 0.0, 0.0], [12.0, 0.0, 0.0]])
        segments = [((1, 3), "AGS", input_motif_coords)]

        # The design's binder sits ~190 A from where the input motif was, far past
        # MOTIF_RMS_TOL, but it is the only window the right length, so it is the best
        # (only) hit.
        design_binder_residues = [
            ("ALA", [200.0, 0.0, 0.0]), ("GLY", [201.0, 0.0, 0.0]), ("SER", [202.0, 0.0, 0.0]),
        ]
        structure = Structure.Structure("design")
        model = Model.Model(0)
        structure.add(model)
        model.add(_chain_of_ca_residues("A", self._TARGET_RESIDUES))
        model.add(_chain_of_ca_residues("B", design_binder_residues))
        design_path = tmp_path / "design.pdb"
        io = PDBIO()
        io.set_structure(structure)
        io.save(str(design_path))

        spans = locate_segments(str(design_path), "B", input_target, segments)

        assert spans == [(0, 3)]
