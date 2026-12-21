# Architecture

## Research flow

```mermaid
flowchart LR
  A[Rights-cleared corpus<br/>kept outside Git] --> B[Parse and extract]
  B --> C[Canonical recipe representation]
  C --> D[Versioned PZT candidate model]
  D --> E[Generate switches]
  E --> F[Replay and validate]
  F --> G[Candidate evidence and evaluation report]
  G --> H[Researcher review]
  H --> I[Versioned study instrument]
  I --> J[CHART participant workflow]
  J --> K[Private response store]
  K --> L[Authenticated export and analysis]
```

## Main code areas

- `pzt_core` parses recipe text, extracts candidate ingredients and operations, canonicalizes concepts and records evidence.
- `pzt_levenshtein`, `pzt_transfer_v2`, `pzt_semantic`, `pzt_exploratory` and `pzt_detailed` preserve distinct model hypotheses and evaluation contracts. They are not interchangeable release labels.
- `pzt_experiment` validates study configuration, freezes instruments, serves participant and researcher routes, and supports analysis.
- `deploy/chart` contains reusable application packaging and infrastructure templates. Deployment requires operator-owned configuration supplied outside the repository.

## Trust boundaries

The participant interface, researcher administration and cloud/provider integrations have different privileges. Participant responses and identifiers belong in the configured private data store. Provider credentials and runtime settings are injected at deployment time. Tests replace external providers with synthetic implementations and use `example.invalid` identities.

Model candidate generation, exact replay, instrument QA, research governance and human evidence are separate boundaries. Passing a code or replay gate cannot substitute for governance approval or participant findings.
