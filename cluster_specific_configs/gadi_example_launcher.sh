#!/bin/bash
# qsub -P $PROJECT -l storage=scratch/$PROJECT cluster_specific_configs/gadi_example_launcher.sh
# Project and storage are given at submit time: PBS directives cannot read variables.
#PBS -q normal
#PBS -l ncpus=2
#PBS -l mem=8GB
#PBS -l walltime=06:00:00
#PBS -l wd
#PBS -N pdj_e2e
#PBS -j oe
set -u
REPO=${PBS_O_WORKDIR:-$PWD}
export NXF_HOME=/scratch/$PROJECT/$USER/nextflow_home   # not $HOME: /home is 10GB
mkdir -p "$NXF_HOME"

module load nextflow/25.10.3
cd "$REPO" || exit 1

echo "=== e2e began $(date -u) on $(hostname -s) ==="
nextflow -version 2>&1 | sed -n 3p
rm -f "$REPO/e2e_trace.txt" "$REPO/e2e_report.html"
echo "launching: -profile gadi,bindcraft_denovo  num_designs=1"

nextflow run main.nf \
    -profile gadi,bindcraft_denovo \
    --num_designs 1 \
    -resume \
    -with-trace "$REPO/e2e_trace.txt" \
    -with-report "$REPO/e2e_report.html"
RC=$?

echo "=== e2e finished $(date -u) rc=$RC ==="
echo "--- per-task timings and resources ---"
[ -f "$REPO/e2e_trace.txt" ] && column -t "$REPO/e2e_trace.txt" | head -20
exit $RC
