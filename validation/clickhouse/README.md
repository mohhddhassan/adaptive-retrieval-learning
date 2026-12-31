# ClickHouse® curriculum validation

This optional lab is independent of the study application. Run these commands from validation/clickhouse with Python 3.10 or newer.

```sh
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
.venv/bin/python -m unittest -v
.venv/bin/python validate.py
```

The offline audit checks curriculum IDs, lesson and question coverage, experiment references and content fingerprints. Read reports/coverage.md or reports/coverage.json. These local outputs are ignored by Git. A missing mapping, invalid reference or changed fingerprint fails the command. A successful audit leaves the actual content checks pending.

## Disposable single node

With Docker Engine and Compose v2 supporting up --wait, run the following against a local Docker context.

```sh
.venv/bin/python validate.py --smoke
```

The single profile uses a fresh project name, an internal network, no published ports and project volumes. Allow space for the image and up to 3 GiB of container memory. The runner checks the exact server version and a sum using the bundled client inside the container. It records the local image ID and requests removal of the temporary project and volumes even on failure. The first run needs registry access. Never point this at a production Docker context.

If interrupted, inspect docker compose ls -a and confirm the exact arl-lab- project before using docker compose -f compose.yaml -p PROJECT --profile single down --volumes. Avoid global cleanup commands.

## Review workflow

Each coverage.yaml item uses its permanent question ID or a concept ID with the suffix .lesson. All require a source check and human review. The method describes future work. Reference items have no runtime check. Automated checks will assert repeatable outcomes. Experimental checks will collect observations under recorded conditions. Only the single-node smoke test runs in this phase. The remaining lab names describe planned environments.

For changed items, inspect the content and experiment links, invalidate previous evidence and update only the affected sha256 values using validate.inventory(validate.COURSE) from Python. Hashes cover the parsed item, including answer material and review flags. Never mark a concept reviewed from a coverage result. Run the audit again and review the diff.

[ClickHouse release](https://github.com/ClickHouse/ClickHouse/releases/tag/v26.8.81.5-lts) and [Compose profiles](https://docs.docker.com/compose/how-tos/profiles/)

ClickHouse is a registered trademark of ClickHouse, Inc.
