#!/usr/bin/env python3
"""PartialCraft design processor.

Normalises PartialCraft batch output for the ProteinDJ fold-design contract:
binder as chain A, targets after it, contiguous renumbering, globally sequential
fold_id, and a pc_* metadata JSON per design.

Differs from analyse_bindcraft.py in two ways that PartialCraft forces:

- The binder is identified by matching the CSV's Sequence against the chains of
  the output PDB. The fork scores the trajectory output with target=A and
  binder=B hardcoded (functions/pyrosetta_utils.py score_interface,
  src/analysis/structure_analyzer.py), so B is the fallback. The binder chain id
  in the input PDB does not carry over to the output and is not used here.
- The motif mask is built by matching backbone coordinates, not sequence. A
  segment named in `positions` keeps its input backbone, and its numbering moves
  when region_lengths resize the binder, so the input residue numbers do not
  locate it in the output. The input is superposed on the design through the
  target, which both share, and each segment is then found by the binder window
  whose CA coordinates match.
- Motifs are always held through downstream sequence design. The designed
  interface residues are held too when --fix_interface_residues is set, in
  either design mode.
"""

import argparse
import csv
import json
import re
from difflib import SequenceMatcher
from pathlib import Path

import numpy as np
from Bio.PDB import (Chain, Model, PDBIO, PDBParser, Structure,
                     Superimposer)
from Bio.PDB.Polypeptide import protein_letters_3to1

STANDARD = " "


def three_to_one(resname):
    try:
        return protein_letters_3to1[resname.capitalize()]
    except KeyError:
        try:
            return protein_letters_3to1[resname.upper()]
        except KeyError:
            return "X"


def chain_sequence(chain):
    return "".join(three_to_one(r.get_resname()) for r in chain if r.id[0] == STANDARD)


def chain_length(chain):
    return len([r for r in chain if r.id[0] == STANDARD])


def parse_ranges(spec):
    """'5-20,45' -> [(5, 20), (45, 45)]. Chain prefixes are tolerated and dropped.

    Sorted, because locate_segments scans the design binder N to C and never looks back,
    so a spec written out of order would leave its earlier segments unfindable.
    """
    out = []
    if not spec:
        return out
    for part in str(spec).split(","):
        part = part.strip()
        if not part:
            continue
        part = re.sub(r"^[A-Za-z]+", "", part)
        if "-" in part.lstrip("-"):
            lo, hi = part.split("-", 1)
            out.append((int(lo), int(hi)))
        else:
            out.append((int(part), int(part)))
    return sorted(out)


def standard_residues(chain):
    return [r for r in chain if r.id[0] == STANDARD and "CA" in r]


def read_input_motif(input_pdb, binder_chain, positions):
    """Target residues for framing, plus each fixed segment's CA coordinates."""
    model = next(iter(PDBParser(QUIET=True).get_structure("in", input_pdb)))
    binder, target = None, []
    for chain in model:
        if chain.id == binder_chain:
            binder = chain
        else:
            target += standard_residues(chain)
    if binder is None:
        raise ValueError(f"binder chain {binder_chain} not found in {input_pdb}")
    if not target:
        raise ValueError(f"no target chain in {input_pdb} to superpose on")

    by_resseq = {r.id[1]: r for r in standard_residues(binder)}
    segments = []
    for lo, hi in parse_ranges(positions):
        residues = [by_resseq[i] for i in range(lo, hi + 1) if i in by_resseq]
        if len(residues) != hi - lo + 1:
            print(f"  warning: positions {lo}-{hi} not fully present in the input binder")
        if residues:
            segments.append((
                (lo, hi),
                "".join(three_to_one(r.get_resname()) for r in residues),
                np.array([r["CA"].get_coord() for r in residues]),
            ))
    return target, segments


def target_frame(input_target, design_target):
    """Rotation and translation carrying input coordinates into the design frame.

    Paired on the target sequence, so a cropped or renumbered target still aligns.
    """
    in_seq = "".join(three_to_one(r.get_resname()) for r in input_target)
    de_seq = "".join(three_to_one(r.get_resname()) for r in design_target)
    moving, fixed = [], []
    matcher = SequenceMatcher(None, in_seq, de_seq, autojunk=False)
    for block in matcher.get_matching_blocks():
        for k in range(block.size):
            moving.append(input_target[block.a + k]["CA"])
            fixed.append(design_target[block.b + k]["CA"])
    if len(fixed) < 3:
        raise ValueError("fewer than 3 target residues shared between the input "
                         "and the design; cannot place the motif")
    sup = Superimposer()
    sup.set_atoms(fixed, moving)
    return sup.rotran, sup.rms, len(fixed)


# Backbone CA RMSD, in angstrom, above which a located segment is flagged as a poor
# structural match. motifscaff_spec's sequence is held regardless -- the user named
# those positions explicitly, so they are masked from downstream sequence design even
# when PartialCraft did not hold their backbone well. This threshold only controls the
# warning, never whether the segment is masked.
MOTIF_RMS_TOL = 2.0


def locate_segments(design_pdb, binder_id, input_target, segments):
    """Map each fixed segment onto a 0-indexed span of the design binder.

    Scanned left to right so repeated segments cannot collapse onto one hit.
    """
    model = next(iter(PDBParser(QUIET=True).get_structure("de", design_pdb)))
    binder_ca, design_target = None, []
    for chain in model:
        residues = standard_residues(chain)
        if chain.id == binder_id:
            binder_ca = np.array([r["CA"].get_coord() for r in residues])
        else:
            design_target += residues
    if binder_ca is None or not design_target:
        raise ValueError(f"{design_pdb} lacks a binder chain {binder_id} or a target")

    (rot, tran), frame_rms, paired = target_frame(input_target, design_target)
    print(f"  target frame: {paired} residues, RMSD {frame_rms:.2f} A")

    spans, cursor = [], 0
    for (lo, hi), seq, coords in segments:
        want = np.dot(coords, rot) + tran
        hits = sorted(
            (float(np.sqrt(((binder_ca[i:i + len(want)] - want) ** 2).sum() / len(want))), i)
            for i in range(cursor, len(binder_ca) - len(want) + 1)
        )
        if not hits:
            print(f"  warning: motif {lo}-{hi} does not fit the remaining binder; "
                  "not masked")
            continue
        rms, idx = hits[0]
        runner_up = f", next {hits[1][0]:.2f} A" if len(hits) > 1 else ""
        if rms > MOTIF_RMS_TOL:
            print(f"  warning: motif {lo}-{hi} ({seq}) backbone RMSD {rms:.2f} A exceeds "
                  f"{MOTIF_RMS_TOL:.1f} A; masking anyway at binder {idx + 1}-{idx + len(want)} "
                  f"since motifscaff_spec always holds its sequence{runner_up}")
        else:
            print(f"  motif {lo}-{hi} at binder {idx + 1}-{idx + len(want)}, "
                  f"RMSD {rms:.2f} A{runner_up}")
        spans.append((idx, idx + len(want)))
        cursor = idx + len(want)
    return spans


def reorder_chains(input_pdb_path, output_pdb_path, binder_id):
    """Write binder as chain A then every other chain, renumbered contiguously."""
    structure = PDBParser(QUIET=True).get_structure("design", input_pdb_path)
    model_in = next(iter(structure))
    chains = {c.id: c for c in model_in}
    if binder_id not in chains:
        raise ValueError(f"binder chain {binder_id} not in design "
                         f"{input_pdb_path} (has {sorted(chains)})")

    ordered = [binder_id] + [c for c in chains if c != binder_id]
    new_structure = Structure.Structure("design")
    new_model = Model.Model(0)
    new_structure.add(new_model)

    lengths, res_num = [], 1
    for new_id, old_id in zip("ABCDEFGHIJKLMNOPQRSTUVWXYZ", ordered):
        new_chain = Chain.Chain(new_id)
        for residue in chains[old_id]:
            new_res = residue.copy()
            hetfield, _, insertion = new_res.id
            new_res.id = (hetfield, res_num, insertion)
            new_chain.add(new_res)
            if hetfield == STANDARD:
                res_num += 1
        new_model.add(new_chain)
        lengths.append(chain_length(new_chain))

    io = PDBIO()
    io.set_structure(new_structure)
    io.save(str(output_pdb_path))
    return lengths


def identify_binder(design_pdb, csv_sequence, fallback_chain):
    """The chain whose sequence is the CSV's Sequence; fallback on no match."""
    structure = PDBParser(QUIET=True).get_structure("design", design_pdb)
    model = next(iter(structure))
    seqs = {c.id: chain_sequence(c) for c in model}
    if csv_sequence:
        target = csv_sequence.strip().upper()
        for cid, seq in seqs.items():
            if seq.upper() == target:
                return cid, False
        for cid, seq in seqs.items():
            if target and (target in seq.upper() or seq.upper() in target):
                print(f"  warning: binder matched chain {cid} only partially")
                return cid, True
    if fallback_chain in seqs:
        print(f"  warning: no sequence match; falling back to chain {fallback_chain}")
        return fallback_chain, True
    raise ValueError(f"cannot identify the binder chain in {design_pdb}; "
                     f"chains present: {sorted(seqs)}")


def build_inpaint_seq(binder_len, target_len, motif_spans, interface_idx=()):
    """False where sequence design may act, True where it must not."""
    mask = [False] * binder_len + [True] * target_len
    for start, end in motif_spans:
        for i in range(start, min(end, binder_len)):
            mask[i] = True
    for i in interface_idx:
        if 0 <= i < binder_len:
            mask[i] = True
    return mask


def interface_indices(design_pdb, binder_id, interface_residues):
    """0-indexed binder positions named by the CSV's InterfaceResidues ('B12,B15').

    Read against the design PDB's own numbering for the binder chain, so it holds
    whatever the trajectory numbered the binder from.
    """
    if not interface_residues:
        return []
    model = next(iter(PDBParser(QUIET=True).get_structure("design", design_pdb)))
    position = {r.id[1]: i for i, r in enumerate(
        r for r in model[binder_id] if r.id[0] == STANDARD)}
    indices = set()
    for token in str(interface_residues).split(","):
        match = re.match(r"^\s*([A-Za-z])(-?\d+)\s*$", token)
        if not match or match.group(1) != binder_id:
            continue
        resseq = int(match.group(2))
        if resseq in position:
            indices.add(position[resseq])
        else:
            print(f"  warning: interface residue {token.strip()} not in the design binder")
    return sorted(indices)


def num(value, cast=float):
    if value is None:
        return None
    text = str(value).strip()
    if text == "" or text.lower() in ("nan", "none", "null"):
        return None
    try:
        return cast(text)
    except ValueError:
        return None


def parse_trajectory_time(value):
    """'0 hours, 7 minutes, 18 seconds' or a bare number -> seconds."""
    if value is None:
        return None
    text = str(value).strip()
    if not text:
        return None
    direct = num(text)
    if direct is not None:
        return direct
    total, found = 0.0, False
    for amount, unit in re.findall(r"([\d.]+)\s*(hour|minute|second)", text, re.I):
        found = True
        total += float(amount) * {"h": 3600, "m": 60, "s": 1}[unit[0].lower()]
    return total if found else None


# Weight-0 monitor columns. esm_pll and the *_hydroph columns are gone from the fork.
MONITORS = (
    "iptm_score", "ipsae_score", "actifptm_score",
    "n_AntiHotspotInterfaceResidues", "AntiHotspotInterfaceFraction",
    "clash_rep", "tgt_excl", "tgt_anch",
)

# The fork writes the binder as chain B whatever it was in the input.
OUTPUT_BINDER_CHAIN = "B"


def metadata_for(row, fold_id, binder_len, target_len, motif_spans, interface_idx,
                 design_mode):
    csv_length = num(row.get("Length"), int)
    if csv_length is not None and csv_length != binder_len:
        print(f"  warning: CSV Length {csv_length} != built binder {binder_len}")

    meta = {
        "fold_id": fold_id,
        "pc_design_mode": design_mode or None,
        "pc_length": binder_len,
        "pc_plddt": num(row.get("pLDDT")),
        "pc_ptm": num(row.get("pTM")),
        "pc_iptm": num(row.get("i_pTM")),
        "pc_pae": num(row.get("pAE")),
        "pc_ipae": num(row.get("i_pAE")),
        "pc_rmsd_target": num(row.get("Target_RMSD")),
        "pc_seed": num(row.get("Seed"), int),
        "pc_plddt_tier": (row.get("pLDDT_tier") or "").strip() or None,
        "pc_time": parse_trajectory_time(row.get("TrajectoryTime")),
        "pc_motif_segments": len(motif_spans),
        "pc_motif_residues": sum(e - s for s, e in motif_spans),
        "pc_inpaint_seq": build_inpaint_seq(binder_len, target_len, motif_spans,
                                           interface_idx),
    }
    for key in MONITORS:
        meta["pc_" + key.lower()] = num(row.get(key))
    return meta


def design_pdb_for(row, input_dir):
    """Find the PDB for a CSV row by its Design name."""
    name = (row.get("Design") or "").strip()
    if not name:
        return None
    candidates = list(input_dir.rglob(f"{name}.pdb"))
    if not candidates:
        m = re.search(r"(batch_\d+_l\d+_s\d+)", name, re.I)
        if m:
            candidates = list(input_dir.rglob(f"{m.group(1)}.pdb"))
    if not candidates:
        return None
    relaxed = [p for p in candidates if "Relaxed" in p.parts]
    return (relaxed or candidates)[0]


def main():
    ap = argparse.ArgumentParser(description="Normalise PartialCraft output for ProteinDJ")
    ap.add_argument("--input_dir", required=True)
    ap.add_argument("--output_dir", required=True)
    ap.add_argument("--binder_chain", required=True,
                    help="binder chain id in the input PDB, used as a fallback")
    ap.add_argument("--input_pdb", default=None,
                    help="the run's input PDB; required to mask a motif")
    ap.add_argument("--positions", default=None,
                    help="fixed binder residue ranges in input numbering")
    ap.add_argument("--design_mode", default=None,
                    help="the PartialCraft design mode this batch was run in")
    ap.add_argument("--fix_interface_residues", action="store_true",
                    help="also hold the designed interface residues through downstream "
                         "sequence design; the motif is always held")
    args = ap.parse_args()

    input_dir = Path(args.input_dir)
    output_dir = Path(args.output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)

    input_target, segments = [], []
    if args.positions:
        if not args.input_pdb:
            raise SystemExit("--positions needs --input_pdb to place the motif")
        input_target, segments = read_input_motif(
            args.input_pdb, args.binder_chain, args.positions)
        print(f"motif: {len(segments)} segment(s) from positions {args.positions}")

    csv_files = sorted(input_dir.glob("batch_*.csv"))
    if not csv_files:
        raise SystemExit(f"no batch_*.csv under {input_dir}")

    fold_id, written, skipped = 0, 0, 0
    for csv_path in csv_files:
        with open(csv_path, newline="") as fh:
            for row in csv.DictReader(fh):
                design_pdb = design_pdb_for(row, input_dir)
                if design_pdb is None:
                    print(f"  skipping {row.get('Design')!r}: no PDB found")
                    skipped += 1
                    continue

                binder_id, uncertain = identify_binder(
                    design_pdb, row.get("Sequence"), OUTPUT_BINDER_CHAIN)
                out_pdb = output_dir / f"fold_{fold_id}.pdb"
                lengths = reorder_chains(design_pdb, out_pdb, binder_id)
                binder_len, target_len = lengths[0], sum(lengths[1:])

                spans = locate_segments(out_pdb, "A", input_target,
                                        segments) if segments else []

                interface_idx = interface_indices(
                    design_pdb, binder_id, row.get("InterfaceResidues")
                ) if args.fix_interface_residues else []

                meta = metadata_for(row, fold_id, binder_len, target_len, spans,
                                    interface_idx, args.design_mode)
                meta["pc_binder_chain_in"] = binder_id
                meta["pc_binder_chain_uncertain"] = uncertain
                with open(output_dir / f"fold_{fold_id}.json", "w") as fh:
                    json.dump(meta, fh, indent=2)

                print(f"fold_{fold_id}: {design_pdb.name} binder={binder_id} "
                      f"len={binder_len} target={target_len} motif={len(spans)}")
                fold_id += 1
                written += 1

    print(f"wrote {written} design(s), skipped {skipped}")
    if written == 0:
        raise SystemExit("no designs processed")


if __name__ == "__main__":
    main()
