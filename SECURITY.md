# Security policy

## Reporting a vulnerability

Do not open a public issue containing credentials, private network details, or exploit instructions. Contact the repository owner privately and include the affected version, impact, and reproduction steps.

## Secrets and local configuration

The repository contains only `config.example.json`. The installer creates `/opt/rackpanel/config.json` locally with mode `0640` and generates a random control API token when one is missing. Never commit the installed configuration, SSH private keys, database files, logs, or backups.

If a credential is committed accidentally, revoke or rotate it first. Removing it from the latest commit is not sufficient because Git history retains previous versions.
