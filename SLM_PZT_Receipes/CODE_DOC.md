# Code overview

This guide maps the current source tree. It describes software components and does not state scientific acceptance or reproduce consortium-authored research documents.

## PZT software

- `pzt_core/` contains canonicalization, extraction, graph construction, semantic coverage, vocabulary and evidence utilities.
- `pzt_detailed/`, `pzt_exploratory/`, `pzt_levenshtein/`, `pzt_semantic/`, and `pzt_transfer_v2/` contain separate model and evaluation implementations.
- `pzt_experiment/` contains study configuration, participant and administrator services, storage adapters, invitation workflows, browser assets and analysis entry points.
- `tests/fixtures/` contains synthetic fixtures used by deterministic tests.

## CHART and deployment

`deploy/chart/` contains application packaging, release and operator utilities. Runtime configuration and credentials must be provided outside Git. See [architecture](../docs/ARCHITECTURE.md), [development](../docs/DEVELOPMENT.md), and [security reporting](../../SECURITY.md).

## Validation scope

Run `make check` for the supported CI subset. A passing run validates the documented code paths against synthetic fixtures; it does not validate a live service, a research instrument, a data corpus, or human outcomes.
