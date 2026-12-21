# SMeLT / PZT

**Similarity Measure Learning for Analogical Transfer** is a research software project for recipe representation and transfer experiments, alongside CHART, a configurable application for preparing human-rating studies.

The code implements canonicalization, graph and semantic representations, candidate ranking, study configuration, participant and administrator workflows, and analysis utilities. Exact software replay or synthetic tests do not establish human transferability, recipe safety, study approval, or scientific validity.

## Start here

- [Research software handoff](docs/RESEARCH_HANDOFF.md)
- [Architecture and data flow](docs/ARCHITECTURE.md)
- [Development and reproducibility](docs/DEVELOPMENT.md)
- [Synthetic interface screenshots](SLM_PZT_Receipes/docs/screenshots/README.md)
- [Contribution guide](CONTRIBUTING.md)
- [Security reporting](SECURITY.md)
- [Data and rights](SLM_PZT_Receipes/docs/DATA_AND_RIGHTS.md)

## Local checks

Requires Python 3.12 and Node.js 22 for the documented checks. From the repository root:

```sh
cd SLM_PZT_Receipes
npm ci
cd ..
make check
```

The check suite uses synthetic fixtures. It does not download the recipe corpus, contact a cloud service, send email, create accounts, or collect participant responses.

## Data and other material

The Apache-2.0 license applies to the project software source. It does not grant rights to third-party datasets, recipe text, partner contributions, papers, logos or other separately owned material. The candidate excludes those materials and any production or participant data. Review [the data and rights note](SLM_PZT_Receipes/docs/DATA_AND_RIGHTS.md) before using any external corpus.

Runtime configuration, participant data, exports, credentials, deployment receipts and production identifiers must stay outside Git.

## License

Software source in this repository is offered under the Apache License 2.0. See [LICENSE](LICENSE). Data and separately owned material have their own rights and are not licensed by that file.
