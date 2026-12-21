# SMeLT / PZT research software

This package contains software for recipe representation, transformation and ranking experiments, together with CHART, a configurable application for preparing and operating human-rating studies.

Start with the repository [technical handoff](../docs/RESEARCH_HANDOFF.md), [architecture](../docs/ARCHITECTURE.md), and [development guide](../docs/DEVELOPMENT.md). The code and synthetic checks demonstrate software behavior only. They do not establish that people accept a transfer, that a study is approved, or that a model is scientifically validated.

## Local checks

From the repository root, install the pinned baseline dependencies and run `make check`. CI and tests use synthetic fixtures. A rights-cleared corpus is required for substantive model evaluation and must remain outside Git unless its license explicitly permits redistribution.

## CHART

The application reads operator-owned configuration. Use `deploy/chart/runtime.example.json` as a shape example only. Replace placeholders, supply credentials through an approved secret store, and review study governance and corpus rights before a real collection. The example does not provision infrastructure and is not a production-ready configuration.
