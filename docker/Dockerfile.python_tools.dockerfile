FROM ubuntu:24.04

SHELL ["/bin/bash", "-o", "pipefail", "-c"]

# Apptainer ignores ENTRYPOINT, so the venv is activated through PATH.
ENV PIP_NO_CACHE_DIR=1 \
    UV_NO_CACHE=1 \
    UV_LINK_MODE=copy \
    PYTHONNOUSERSITE=1 \
    VIRTUAL_ENV=/opt/venv \
    PATH=/opt/venv/bin:${PATH} \
    PROTEINDJ_TOOL=python_tools

ARG DEBIAN_FRONTEND=noninteractive
RUN apt-get update --quiet && \
    apt-get install --no-install-recommends --yes --quiet \
        build-essential \
        ca-certificates \
        coreutils \
        curl \
        dssp \
        git \
        grep \
        pigz \
        procps \
        python3-dev \
        python3-pip \
        python3-venv \
        sed \
        unzip \
        wget && \
    apt-get clean && rm -rf /var/lib/apt/lists/*

RUN python3 -m venv /opt/venv && \
    pip install uv==0.13.13 && \
    uv pip install \
        arpeggia==0.10.2 \
        biopython==1.88 \
        matplotlib==3.11.2 \
        pandas==3.1.2 \
        pdbfixer==1.12.0 \
        prodigy-prot==2.5.1 \
        pyfaspr==0.3.1 \
        pyyaml==6.0.4 && \
    uv pip install \
        torch==2.15.0 \
        torchvision==0.29.2 \
        --index-url https://download.pytorch.org/whl/cpu

COPY smoke/ /opt/smoke/
