process PrepPC {
    label 'python_tools'

    input:
    val(batch_id)
    val(batch_size)
    path(input_pdb)
    path(advanced_json)

    output:
    tuple path("batch_*.json"), path("advanced_settings.json"), val(batch_id)

    script:
    // input_pdb is only resolvable to a real file once staged into the task's work dir at
    // execution time, so this reads the original file at its pre-staging path instead.
    def resolved = params.design_mode == 'partialcraft_motifscaff'
        ? PartialCraftEngine.resolveMotifscaffSpec(params.motifscaff_spec.toString(), new File(params.input_pdb.toString()))
        : [positions: null, regionLengths: null]
    def pc_params = groovy.json.JsonOutput.toJson([
        starting_pdb           : input_pdb.name,
        advanced_json          : advanced_json.name,
        binder_name            : "batch_${batch_id}".toString(),
        number_of_final_designs: batch_size,
        max_trajectories       : batch_size,
        design_mode            : PartialCraftEngine.pcDesignMode(params.design_mode),
        design_length          : params.design_length,
        hotspot_residues       : params.hotspot_residues,
        positions              : resolved.positions,
        region_lengths         : resolved.regionLengths,
        mask_rebuilt_region    : params.design_mode == 'partialcraft_motifscaff',
        omit_AAs               : params.pc_omit_AAs,
        loss_objective         : params.pc_loss_objective,
    ])
    """
    cat > pc_params.json <<'PC_PARAMS_EOF'
${pc_params}
PC_PARAMS_EOF

    python3 <<'PC_PREP_EOF'
import json
import os
from Bio.PDB import PDBParser

with open("pc_params.json") as fh:
    P = json.load(fh)

def nf(value):
    if value is None:
        return None
    text = str(value).strip()
    return None if text == "" else text

def get_protein_chains(pdb_file):
    structure = PDBParser(QUIET=True).get_structure('protein', pdb_file)
    chains = []
    for model in structure:
        for chain in model:
            if any(r.id[0] == ' ' for r in chain) and chain.id not in chains:
                chains.append(chain.id)
    return sorted(chains)

starting_pdb = os.path.basename(P["starting_pdb"])
binder_name = P["binder_name"]

# The existing binder is chain A, as in the other ProteinDJ modes; every other protein chain is target
binder_chain = "A"
chains_list = [c for c in get_protein_chains(starting_pdb) if c != binder_chain]
if not chains_list:
    raise ValueError("No target chains found in %s besides binder chain %s." % (starting_pdb, binder_chain))

hotspots = nf(P["hotspot_residues"])
hotspots = ",".join(h.strip() for h in hotspots.split(',') if h.strip()) if hotspots else ""

settings = {
    "design_path": "designs",
    "binder_name": binder_name,
    "starting_pdb": starting_pdb,
    "chains": ",".join(chains_list),
    "target_hotspot_residues": hotspots,
    "number_of_final_designs": P["number_of_final_designs"],
    "design_mode": P["design_mode"],
    "binder_chain": binder_chain,
}

design_length = nf(P["design_length"])
if design_length:
    settings["lengths"] = ([int(x.strip()) for x in design_length.split('-')]
                           if '-' in design_length else [int(design_length)])

positions = nf(P["positions"])
if positions:
    settings["positions"] = positions

def json_list(raw, name):
    if raw is None:
        return None
    if isinstance(raw, list):
        return raw
    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise ValueError("%s must be a JSON array, got %r" % (name, raw)) from exc
    if not isinstance(parsed, list):
        raise ValueError("%s must be a JSON array, got %r" % (name, raw))
    return parsed

region_lengths = json_list(P["region_lengths"], "region_lengths")
if region_lengths is not None:
    settings["region_lengths"] = region_lengths

settings["mask_rebuilt_region"] = bool(P["mask_rebuilt_region"])

with open(binder_name + ".json", 'w') as fh:
    json.dump(settings, fh, indent=4)
print("wrote %s.json: mode=%s binder_chain=%s target_chains=%s"
      % (binder_name, settings["design_mode"], binder_chain, settings["chains"]))

with open(P["advanced_json"]) as fh:
    advanced = json.load(fh)

omit = nf(P["omit_AAs"])
advanced["omit_AAs"] = ",".join(a.strip() for a in omit.split(',') if a.strip()) if omit else ""

# PartialCraft is used for fold design only as ProteinDJ performs the subsequent steps
advanced["enable_mpnn"] = False
advanced["max_trajectories"] = P["max_trajectories"]
advanced["af_params_dir"] = "/af2params"

loss_objective = nf(P["loss_objective"])
if loss_objective:
    advanced["loss_objective"] = loss_objective

with open("advanced_settings.json", 'w') as fh:
    json.dump(advanced, fh, indent=4)
print("wrote advanced_settings.json")
PC_PREP_EOF
    """
}

process RunPC {
    label 'PC'
    label 'gpu'

    publishDir "${params.out_dir}/run/pc", mode: 'copy', pattern: "*.log"
    publishDir "${params.out_dir}/run/pc", mode: 'copy', pattern: "designs/trajectory_stats.csv"

    input:
    tuple path(settings_json), path(advanced_json), val(batch_id)
    path(filters_json)
    path(input_pdb)

    output:
    path "*.log"
    tuple path("designs/Trajectory/Relaxed/*.pdb"), path("batch_*.csv"), emit: pdbs_csvs, optional: true

    script:
    """
    set -o pipefail
    mkdir -p "\$PWD/tmp"
    export XDG_CACHE_HOME="\$PWD/tmp"
    export MPLCONFIGDIR="\$PWD/tmp"

    python -u /opt/BindCraft/bindcraft_refactored.py \
        --no-pyrosetta \
        --settings ${settings_json} \
        --filters ${filters_json} \
        --advanced ${advanced_json} \
        2>&1 | tee partialcraft_${task.index}.log

    # `|| true` keeps a no-match glob (ls exits 2) from tripping `set -e` and killing the
    # task before the all-rejected fallback below runs.
    pdb_file=\$(ls designs/Trajectory/Relaxed/*.pdb 2>/dev/null) || true
    if [[ -n "\${pdb_file}" ]]; then
        mv designs/trajectory_stats.csv batch_${batch_id}.csv
    else
        echo "All designs were rejected"
    fi
    """
}

process AnalysePC {
    label 'python_tools'
    publishDir "${params.out_dir}/run/pc", mode: 'copy', pattern: "partialcraft_analysis.log"

    input:
    path(pdbs_csvs)
    path(input_pdb)

    output:
    tuple path("processed/*.pdb"), path("processed/*.json"), emit: pdbs_jsons
    path "partialcraft_analysis.log"
    path("partialcraft_metadata.jsonl"), topic: metadata_ch_fold

    script:
    // input_pdb is only resolvable to a real file once staged into the task's work dir at
    // execution time, so this reads the original file at its pre-staging path instead.
    def positions = params.design_mode == 'partialcraft_motifscaff'
        ? PartialCraftEngine.resolveMotifscaffSpec(params.motifscaff_spec.toString(), new File(params.input_pdb.toString())).positions
        : null
    """
    python /scripts/analyse_partialcraft.py \
        --input_dir ./ \
        --output_dir processed \
        --binder_chain A \
        --input_pdb ${input_pdb} \
        --design_mode ${PartialCraftEngine.pcDesignMode(params.design_mode)} \
        ${positions ? "--positions '${positions}'" : ''} \
        ${params.pc_fix_interface_residues ? '--fix_interface_residues' : ''} \
        2>&1 | tee partialcraft_analysis.log

    python /scripts/metadata_converter.py \
        --converter pc \
        --input_dir processed \
        --input_ext .json \
        --output_file partialcraft_metadata.jsonl
    """
}
