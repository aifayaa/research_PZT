# Security policy

This repository contains research software and is not, by itself, a reviewed production service. Do not deploy it with real participants without an independent review of authentication, privacy, retention, recovery and operational controls.

Please report suspected vulnerabilities privately through GitHub's **Report a vulnerability** flow for this repository. Do not include credentials, participant data or exploit details in a public issue. Maintainers will acknowledge reports and coordinate a fix and disclosure window with the reporter.

Never commit secrets, runtime configuration, account identifiers, personal contact details, database files, participant exports or invitation links. If a credential is exposed, revoke or rotate it at its provider; deleting the file from a later commit does not invalidate it.
