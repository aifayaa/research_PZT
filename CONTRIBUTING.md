# Contributing

## Before opening a change

- Keep changes focused and explain the scientific or operational reason.
- Preserve older model versions and refutations; do not rewrite a historical result to make a later model look stronger.
- Treat exact replay as an explanation check, not as evidence of human acceptance.
- Use synthetic data in tests and examples. Do not add participant data, private exports, real email addresses, secrets, or live deployment receipts.
- Check the source and redistribution rights for datasets, papers, translations, images and partner material before adding them.

## Local checks

From the repository root, run:

```sh
make check
```

For Python changes, keep deterministic tests and synthetic fixtures. For frontend changes, run the JavaScript syntax check and production build. Document any check that needs a separately licensed corpus or unavailable service; never substitute a synthetic result for real research evidence.

## Pull requests

Describe the behavior changed, the evidence used, the checks run and any remaining limitations. Mark whether a result is synthetic, technical QA, or human research evidence. Do not include production screenshots or operational configuration.
