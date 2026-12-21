# Public release audit

Audit date: 2026-12-21

## Release scope

The candidate is a curated software snapshot for SMeLT/PZT and CHART. Apache-2.0 is selected for software source. The candidate excludes the external recipe corpus, participant data, exports, deployment receipts, operational logs, research-source Word documents and scientific contract/evaluation material derived from those documents. Project documentation states the technical boundaries only.

The public `main` tree contains a 200-line file named `all_recipes_sample_200.ndjson`. Inspection of all entries found repeated fictional recipe templates (for example, `Dessert Recipe 1` through `Sandwich Recipe 200`), not records from the external corpus. The file is removed from the candidate's current tree. The retained Git history contains that synthetic fixture only; it does not contain the external corpus. No history rewrite is needed to remove a corpus copy.

The upstream `corbt/all-recipes` dataset card does not provide redistribution terms in the record checked on the audit date. The candidate does not include that dataset. Future corpus use requires a separately recorded rights basis.

## Identity and secret review

The reviewed Git history attributes the existing public base and the candidate snapshot to `aifayaa`. This matches the project owner's explicit choice of Apache-2.0 for software source. A source scan found no known credentials, participant exports, production runtime settings, production identifiers, or project-specific deployment hostname in the candidate. Provider identifiers in tests are unmistakable placeholders.

## Validation

- `make check`: 24 deterministic Python tests, JavaScript syntax checks, and CSS build passed on the pre-documentation cleanup candidate. The workflow is rerun on this final candidate.
- `npm audit --audit-level=moderate`: no reported vulnerabilities in the npm dependency tree at the prior audit; re-run on the final candidate.
- `python -m compileall` over the research and deployment modules passed on the pre-documentation cleanup candidate; re-run on the final candidate.
- The full Python suite is not the documented CI target and requires additional cloud and machine-learning dependencies.

This audit concerns the source release only. It is not a live-service security assessment, scientific validation, study approval, or production-readiness claim.
