# Data and rights boundary

The Apache-2.0 license in this repository applies to project software source only. It does not apply to third-party datasets, recipe text, partner contributions, papers, translations, screenshots or other separately owned material.

The project has used the Hugging Face dataset [`corbt/all-recipes`](https://huggingface.co/datasets/corbt/all-recipes). The dataset card does not state redistribution terms in the record checked on 2026-12-21. The candidate release tree contains no copy of that corpus. The earlier file `all_recipes_sample_200.ndjson` in public `main` is a synthetic fixture made from repeated fictional templates; inspection of all 200 entries found no records copied from the upstream corpus. The candidate removes that fixture from its current tree.

The candidate also excludes partner source documents, derived scientific contracts, paper drafts, and research evaluation reports pending their separate provenance and reuse review. Do not infer permission from public availability or prior use in a local experiment.

Before using any external corpus in a participant study or publication, record the rights basis and exact source revision with the study record. If permission does not cover redistribution, keep the data outside Git and provide instructions for an authorized researcher to obtain it. Apply the same review to partner materials, source documents, translations, screenshots, logos and paper drafts.

CI and public examples use synthetic recipe text. Synthetic examples are software fixtures, not scientific observations and not evidence for the research hypothesis.
