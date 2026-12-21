# Reproducible software checks

Start with the root [technical handoff](../docs/RESEARCH_HANDOFF.md), [architecture](../docs/ARCHITECTURE.md), and [development guide](../docs/DEVELOPMENT.md). This repository provides implementations for PZT representations and transfer experiments, CHART study workflows, and deterministic synthetic fixtures.

## Reproduction boundary

The checked-in synthetic fixtures support software checks only. They are not a research corpus and cannot support scientific performance claims. Substantive evaluation requires an independently authorized corpus, recorded source revision, configuration, environment, and outputs. Keep restricted input data and derived participant-level records outside Git.

The software test command is `make check`. Results establish behavior for the selected synthetic fixtures only; they do not establish human transferability, study approval, production readiness, or corpus rights.
