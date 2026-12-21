# Synthetic screenshots

The HTML preview in this directory is a deterministic, offline illustration of the participant portal. It contains fictional study content and no participant data. To render it with Chromium:

```sh
chromium --headless --disable-gpu --no-sandbox --window-size=1280,900 \\
  --screenshot=synthetic-participant-portal.png \\
  file://$PWD/docs/screenshots/synthetic-participant-portal.html
```

This preview is not a capture of a live deployment and does not imply research or production readiness.
