# Research software handoff

This repository provides research software and a study application. Use the handoff to reproduce code behavior and preserve a clear boundary between software evidence and study evidence.

## Corpus and rights

A downloaded corpus is not cleared for redistribution or participant-facing use merely because it is publicly accessible. The external `corbt/all-recipes` dataset card did not provide redistribution terms at the 2026-12-21 audit. The repository excludes that corpus and uses synthetic fixtures for CI. Keep authorized corpora outside Git unless their terms explicitly permit redistribution. Record source, revision, retrieval date, transformation steps and a cryptographic manifest in the private research record.

Do not commit participant responses, identifiable exports, runtime configuration, credentials or deployment receipts.

## Reproduce software checks

From the repository root, run `make check`. This executes the documented deterministic checks against synthetic fixtures. Keep each substantive evaluation in a new private output directory and record its code revision, input fingerprint, command, environment, results and failures.

## CHART boundary

The application code supports study configuration, participant and administrator workflows, and analysis. A software build or a synthetic test does not mean that a study is approved, recruiting or ready to collect data. The institution and responsible research team must establish the applicable participant information, governance and permissions for any real study.
