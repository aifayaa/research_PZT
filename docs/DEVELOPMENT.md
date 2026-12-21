# Development and reproducibility

## Requirements

- Python 3.12 for the documented CI environment.
- Node.js 22 for frontend checks and the CSS build.
- R only for the optional crossed ordinal analysis path.

Install and run the synthetic check suite from the repository root:

```sh
cd SLM_PZT_Receipes
npm ci
cd ..
make check
```

The frontend build writes its generated CSS into the source tree. Review the diff afterward and keep it only when the build change is intended.

## Reproducible model work

Record the Git commit, Python and package versions, operating system, CPU/GPU mode, seed, corpus fingerprint, command line and output hashes. Use new output paths and retain failure reports. Large corpus results are not part of this repository.

Embeddings are loaded from an explicitly pinned model revision. Do not add a silent model fallback or network download to a research run. Where a run resumes a checkpoint, identify the reused artifact and state which phases were and were not independently repeated.

## CI scope

GitHub Actions runs a focused deterministic Python regression set and frontend syntax/build checks over synthetic fixtures. A passing workflow verifies software behavior only. It does not verify a live cloud deployment, data rights, study governance or human transferability.
