# Security considerations

Use this application only against IBM QRadar deployments for which you have explicit authorization. Run it outside the appliance with a service identity scoped to the required visibility and permissions.

## Credentials and transport

- Supply an Authorized Service SEC token through the masked desktop field or a local, approved secret-management process. Do not paste it into configuration files, command-line arguments, source code, issues, or screenshots.
- Keep TLS verification enabled. For authorized lab compatibility options, use a trusted local CA and independently verify the expected SHA-256 certificate fingerprint before configuring it.
- The application makes no live requests on startup and requires explicit live execution. It does not modify QRadar deployment settings, execute SSH commands, or perform remediation.
- API searches and telemetry visibility depend on your security profile. Incomplete results cannot be treated as evidence that the system is healthy.

## Local data and publication

- Store reports in an access-controlled folder. They may contain log source names, identifiers, offense information, and operational telemetry.
- Each deployment should have a unique environment label, configuration file, token variable, and output directory.
- Never commit real configuration files, private CA material, tokens, live reports, or screenshots containing sensitive operational data. The repository contains only synthetic fixtures and a non-routable example configuration.
- Revoke and rotate credentials promptly if there is any reason to believe they were exposed.

If reporting a security issue, please provide a sanitized reproduction instead of real credentials or customer information.

