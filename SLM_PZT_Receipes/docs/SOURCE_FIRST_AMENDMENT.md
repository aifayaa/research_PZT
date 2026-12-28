# Source-first research amendment

Source-first freezes reverse the ordered pair before scoring. The historic recipe positions and list assignments stay fixed. Strong, low and random describe the original sampling strata. The amendment receipt ranks the directional structural-switch ratio within the 90 selected pairs in ascending order, assigning tied values their lowest rank.

## Rehearsal and authorized cutover

1. Obtain scientific approval for the revised wording and explicit release authorization. Recheck the live study, campaign, editable draft, running image, instrument fingerprint, and started/completed/response counts immediately before cutover.
2. Quiesce admissions and writers, verify a restorable backup, and make a separate writable copy of the complete data directory. Retain the prior image, configuration and source directory. Use the production-compatible candidate and verified baseline. Preserve the internal data path when serving the candidate.
3. Run the operator with the source configuration, fresh offline copy, approved governance file and hashes verified against the running version. If any check fails, discard the candidate copy and restart from a fresh snapshot.

   ```sh
   python -m deploy.chart.source_first_release \
     --config /config/runtime.json --offline-copy /candidate-data \
     --source "$SOURCE_STUDY" --expected-protocol "$SOURCE_PROTOCOL_HASH" \
     --expected-instrument "$SOURCE_INSTRUMENT_HASH" --governance "$APPROVED_GOVERNANCE"
   ```

4. Inspect the new version's source-first receipt. Verify original scientific rows and protocol against the snapshot, check SQLite integrity, and verify an empty new response database. Exercise both mounted studies on a disposable rehearsal copy. Check that the one public admission campaign points to the new study and the original study rejects participant reads and submissions. With the original browser, verify fresh admission, consent and zero progress on the new study. Historical data remain available in the separate restricted export.
5. After authorized cutover, check the public entry and the first genuine response through the restricted export. Confirm study, campaign, direction, recipe IDs and phase. Once any new participation has occurred, reconcile writes before rollback. Never restore an old snapshot over later responses.

## Analysis

Download a separate restricted JSON or ratings CSV export from each study's administration page. The campaign ID identifies that study's public collection campaign. The recipe IDs determine familiarity in each role. Use the revised pool's directional evidence and preserve the original sampling strata.

Generate a descriptive summary once per JSON export. The summary checks the protocol, frozen stimuli, pair evidence and response direction, and reports a 1–6 rating distribution per phase. It includes incomplete research sessions and excludes debug ratings. Older exports without study or campaign metadata retain null identifiers. The adaptation-ease model measures a different judgment.

```sh
python -m pzt_experiment.example_summary historical.json
python -m pzt_experiment.example_summary source-first.json
python -m unittest tests.test_source_first_release
```
