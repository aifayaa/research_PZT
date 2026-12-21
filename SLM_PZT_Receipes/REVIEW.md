# Software review scope

Review code changes for reproducibility, input validation, evidence lineage, access boundaries, data isolation and regressions in the deterministic synthetic test suite.

The CI suite does not use a production database, call cloud services, send email, create accounts or collect participant responses. Its results are limited to the tested software behavior.

Scientific interpretation, rights to source documents or datasets, study governance and human transferability require their own source records and responsible review. They are not established by code review or test results.
