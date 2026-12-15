# PartialCraft, PyRosetta-free. Built for ProteinDJ v3, which is commercial-use clean.
#
# Follows the same shape as Dockerfile.bindcraft.dockerfile: Miniforge pinned, the env on
# PATH rather than activated (apptainer ignores ENTRYPOINT), one env YAML per backend.
#
# Differences from the bindcraft image, both deliberate:
#   - ColabDesign is pinned to e31a56fe, the commit src/custom_design/colabdesign was
#     forked from. That partial copy patches individual files and inherits the rest
#     through the model class's MRO, so both halves must come from one upstream state.
#   - nudgeMPNN is installed, for PartialCraft's developability terms.
#
# PyRosetta is absent and the build fails if it can be imported. PartialCraft runs with
# --no-pyrosetta, which uses FreeBindCraft's OpenMM/FreeSASA/sc/FASPR substitutes; the
# four binaries are vendored in PartialCraft's functions/.
#
# Built through bake, like every other image:
#
#   cd docker && docker buildx bake partialcraft-cuda
ARG GPU_BACKEND=cuda
ARG ROCM_VERSION=7.0.2

FROM nvidia/cuda:12.8.0-base-ubuntu24.04 AS base-cuda
FROM rocm/dev-ubuntu-24.04:${ROCM_VERSION} AS base-rocm

# ---- Shared system deps + Miniforge ----
FROM base-${GPU_BACKEND} AS common
ARG MINIFORGE_VERSION=26.9.4-2

SHELL ["/bin/bash", "-o", "pipefail", "-c"]

ENV PIP_NO_CACHE_DIR=1 \
    PYTHONNOUSERSITE=1 \
    PYTHONUNBUFFERED=1 \
    CONDA_PREFIX=/opt/conda/envs/BindCraft \
    PATH=/opt/conda/envs/BindCraft/bin:/opt/conda/bin:${PATH}

ARG DEBIAN_FRONTEND=noninteractive
RUN apt-get update --quiet && \
    apt-get install --no-install-recommends --yes --quiet \
        build-essential \
        ca-certificates \
        git \
        libgfortran5 \
        procps \
        wget && \
    apt-get clean && rm -rf /var/lib/apt/lists/*

RUN wget -q "https://github.com/conda-forge/miniforge/releases/download/${MINIFORGE_VERSION}/Miniforge3-${MINIFORGE_VERSION}-Linux-x86_64.sh" -O /tmp/miniforge.sh && \
    bash /tmp/miniforge.sh -b -p /opt/conda && rm /tmp/miniforge.sh

# ---- CUDA environment ----
FROM common AS build-cuda
COPY envs/partialcraft-cuda.yml /tmp/env.yml
# A separate env: updating base makes mamba delete itself while pip is still running.
RUN mamba env create -y -f /tmp/env.yml && mamba clean -afy

# ---- ROCm environment ----
FROM common AS build-rocm

# which are only provided by the -dev packages.
RUN apt-get update --quiet && \
    apt-get install --no-install-recommends --yes --quiet \
        build-essential \
        ca-certificates \
        procps \
        python3-pip \
        rccl-dev \
        rocsolver-dev \
        rocblas-dev \
        rocsparse-dev \
        rocfft-dev \
        miopen-hip-dev \
        hipfft-dev \
        hipsparse-dev \
        hipsolver-dev \
        hiprand-dev \
        hipblas-dev \
        hipblaslt-dev \
        libdw1t64 \
        hipcub && \
    apt-get clean && rm -rf /var/lib/apt/lists/*
COPY envs/partialcraft-rocm.yml /tmp/env.yml
RUN mamba env create -y -f /tmp/env.yml && mamba clean -afy
ENV UV_NO_CACHE=1 \
    UV_LINK_MODE=copy
RUN "${CONDA_PREFIX}/bin/python" -m pip install uv
COPY envs/partialcraft-rocm-pip.txt /tmp/requirements.txt
RUN uv pip install --python "${CONDA_PREFIX}/bin/python" -r /tmp/requirements.txt
ENV JAX_PLATFORMS=rocm,cpu \
    OPENMM_PLATFORM_ORDER=HIP,OpenCL,CPU \
    OPENMM_DEFAULT_PLATFORM=HIP \
    XLA_FLAGS='--xla_gpu_enable_command_buffer= --xla_gpu_autotune_level=0' \
    AMD_COMGR_CACHE_DIR=/tmp/amd_comgr_cache

FROM build-${GPU_BACKEND} AS final
ARG GPU_BACKEND
ARG PARTIALCRAFT_REV=main
ARG NUDGEMPNN_REV=main
ENV PROTEINDJ_TOOL=partialcraft \
    PROTEINDJ_GPU_BACKEND=${GPU_BACKEND}

RUN pip install --no-deps git+https://github.com/sokrypton/ColabDesign.git@e31a56fe1d9b4de25c8697f3a28b75892941cc72

# nudgeMPNN is installed from a clone rather than a URL because pip writes the URL it was
# given into dist-info/direct_url.json.
RUN git clone --filter=blob:none https://github.com/HardyLaboratory/PartialCraft.git /opt/BindCraft && \
    { git -C /opt/BindCraft checkout --detach "origin/${PARTIALCRAFT_REV}" 2>/dev/null || \
      git -C /opt/BindCraft checkout --detach "${PARTIALCRAFT_REV}"; } && \
    git clone --filter=blob:none https://github.com/HardyLaboratory/NudgeMPNN.git /tmp/nudgempnn && \
    { git -C /tmp/nudgempnn checkout --detach "origin/${NUDGEMPNN_REV}" 2>/dev/null || \
      git -C /tmp/nudgempnn checkout --detach "${NUDGEMPNN_REV}"; } && \
    git -C /tmp/nudgempnn rev-parse HEAD > /opt/NudgeMPNN.rev && \
    uv pip install --no-deps /tmp/nudgempnn && \
    rm -rf /tmp/nudgempnn

RUN chmod +x /opt/BindCraft/functions/DAlphaBall.gcc \
             /opt/BindCraft/functions/dssp \
             /opt/BindCraft/functions/FASPR \
             /opt/BindCraft/functions/sc

# The licence claim this image exists to make: PyRosetta must not be importable.
RUN ! python -c "import pyrosetta" 2>/dev/null && \
    python -c "import jax, colabdesign, nudgempnn, openmm, freesasa, pdbfixer" && \
    test -f /opt/BindCraft/bindcraft_refactored.py

ENV BINDCRAFT_HOME=/opt/BindCraft
WORKDIR /opt/BindCraft

COPY smoke/ /opt/smoke/
