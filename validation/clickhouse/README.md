# ClickHouse® curriculum validation

This optional lab is independent of the study application. Run these commands from validation/clickhouse with Python 3.10 or newer.

```sh
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
.venv/bin/python -m unittest -v
.venv/bin/python validate.py
.venv/bin/python evidence.py --check-plan
```

The offline audit checks curriculum IDs, lesson and question coverage, experiment references and content fingerprints. Read reports/coverage.md or reports/coverage.json. These local outputs are ignored by Git. A missing mapping, invalid reference or changed fingerprint fails the command. The coverage table reads the review status from the course. Only a separate evidence check evaluates lab results.

## Consolidate evidence offline

The current plan links 132 questions and 21 lessons to 52 experiments. Three questions require documentation alone. There are 230 required links across the plan and 50 items depend on more than one experiment. Another 11 links provide supplementary context. They cannot satisfy a required check or block an individual item. All 156 bundled items are marked reviewed. Check any future revisions against the cited sources and the scope of the experiment before approving them. CI runs the Python tests, coverage audit and `evidence.py --check-plan` after installing dependencies. These checks read the local inventory without Docker, private reports or external documentation requests.

Pass the exact JSON files you intend to review. One successful run is enough to start a partial matrix. The example below uses the most recent single-node file. Save a copy before repeating a single-node experiment, which replaces that file.

```sh
.venv/bin/python evidence.py reports/results.json
```

For a complete review, copy selected results from both machines under the ignored `reports/selected/` directory with distinct names. Preserve their contents. Substitute your filenames in this example.

```sh
.venv/bin/python evidence.py --require-complete \
  reports/selected/single.json reports/selected/distributed.json \
  reports/selected/performance.json reports/selected/operations.json \
  reports/selected/rolling-standard.json reports/selected/mismatch-standard.json \
  reports/selected/backup-v2.json reports/selected/mismatch-v2.json
```

Each invocation builds a new matrix using only the named files. Read `reports/verification.md` for the review table and `reports/verification.json` for input digests, runs, profiles, case counters and item hashes. Keep raw reports locally for the actual SQL, settings and observed values. No raw commands or server outputs are copied into the matrix. Do not commit reports.

| Evidence | Meaning |
| --- | --- |
| collected | All required lab records for this item are present. Check their scope and the linked sources. |
| partial | A linked experiment or a required profile is outstanding. |
| missing | No linked pass was supplied. |
| blocked | A selected case failed, was inconclusive or conflicts with a pass. Inspect the attempts. |
| reference | Review the sources directly. There is no runtime case. |

The tool checks run identity, suite membership, pinned version and image records, available recovery and cleanup results, SQL observations, case-specific assertions and matching item IDs. Plan v2 binds each new case to an experiment revision, its required and supplementary mapping, and required item fingerprints. Only the top-level boolean review flag is excluded from each content digest. CI verifies the 12 content changes and 35 mapping or source changes against the frozen v1 inventory in `evidence/`.

The matrix records the current content fingerprint, original fingerprint and required experiments, mapping digest and review digest for each item. A review flag change alone leaves technical evidence valid. The transition column separates unchanged items, clarifications, additional links, documentation and material changes. The item state still depends on current required observations.

The six historical inputs are recognized by project and exact file digest. Keep their bytes intact. Unregistered records without v2 metadata are rejected. Registered files must pass the original mapping checks and the applicable observation checks. Older records missing individual hashes still require manual provenance review. The old single-node ports case can contain three retired networking links. Only the current mapping counts.

The archive preserves 54 original passing cases. Of these, 52 can contribute to the current plan. The old backup lacks an approved-disk permission probe. The old standard mismatch contains the prior scenario fingerprint. Both remain visible as archived attempts. The lightweight mismatch supplies the comparison profile. The standard rolling observation still demonstrates quorum during drain for the new deployment link.

Run the following separately on a local Docker host and check for successful recovery and cleanup each time. Keep each printed project directory. Copy its results.json to a fresh filename as shown in the eight-input example above. Fresh v2 runs can also supply all required cases without any archived files.

```sh
.venv/bin/python validate.py --experiment backup --profile standard
.venv/bin/python validate.py --experiment mismatch --profile standard
```

The two upgrade cases `rolling` and `mismatch` need lightweight and standard evidence. Each experiment counts once. The controlled transfer fault does not establish a checksum mismatch. Use the recorded object-store provider when interpreting S3 results.

Identical files count once. The tool rejects inconsistent copies of a project, invalid evidence or incomplete teardown before replacing the outputs. A failed, errored or inconclusive case in a completed run produces a nonzero exit and a diagnostic matrix. Conflicting attempts remain visible regardless of file order. After investigating, rerun with the exact files selected for review. Missing cases are allowed in a partial matrix. `--require-complete` also fails for any outstanding experiments or profiles.

A passing record is evidence for review. The importer does not rerun SQL, authenticate the origin of a file, verify factual claims or change course approval. Review the original statements, conditions, exceptions and source text before approval.

### What the experiments demonstrate

The following items use documented behaviour beyond the conditions exercised in the lab. Item IDs omit the common `clickhouse.` prefix.

| Item | Observed in the lab | Supported by the reference |
| --- | --- | --- |
| `replication.q3` | `session` interrupts an established Keeper connection on a running server. | [Replication](https://clickhouse.com/docs/reference/engines/table-engines/mergetree-family/replication) describes startup with existing replicated tables when Keeper is unavailable. |
| `distributed-writes.q4` | `forwarding` compares queued and foreground delivery with `internal_replication=true`. | The [Distributed engine](https://clickhouse.com/docs/reference/engines/table-engines/special/distributed) documents how delivery changes with `internal_replication=false`. |
| `monitoring.q4` | `history` checks retained samples and a counter reset after restart. The spike in the question is hypothetical. | [Metric log](https://clickhouse.com/docs/reference/system-tables/metric_log) describes the historical samples available for investigating a spike. |
| `memory-management.q1` | `limits` checks memory settings and a user limit on one server. | [Query memory limits](https://clickhouse.com/docs/reference/settings/session-settings/max-memory-usage) apply independently on each participating server in the three-server example. |
| `scenario.access-control.q1` | `roles` checks SQL identities, inherited grants and revocation. | [Access management](https://clickhouse.com/docs/concepts/features/security/access-rights) describes file and SQL ownership. Moving clients between identities is a proposed migration procedure. |

When reviewing `backup.q3`, distinguish disk approval from filesystem access. The `backup` experiment tests an unapproved disk separately. On the approved archive it creates a fresh child directory in the disposable volume as the service account, restricts it to mode 500, requires a server permission error on that path, restores mode 700 in a finally block and checks a fresh backup. No host directory permissions change. For `scenario.readonly-replica.q3`, inspect the effective Keeper path in the `rename` output before inferring a path change.

For `scenario.memory-limit.q1`, the query-level failure comes from `spill`. The user-level `limits` result is supplementary. Both require a matching code 241 query log record. In the recorded Kafka replay, 20,000 rows contained 10,000 unique IDs. Check for gaps and duplicates independently. The storage cases use local volumes. Direct S3 backups, remote storage policy configuration and retention require source review. DDL propagation alone cannot establish that historical data was copied.

## Disposable single node

With Docker Engine and Compose v2 supporting up --wait, run the following against a local Docker context.

```sh
.venv/bin/python validate.py --smoke
```

The single profile uses a fresh project name, an internal network, no published ports and project volumes. Allow space for the image and up to 3 GiB of container memory. The runner checks the exact server version and a sum using the bundled client inside the container. It records the local image ID and requests removal of the temporary project and volumes even on failure. The first run needs registry access. Never point this at a production Docker context.

If interrupted, inspect docker compose ls -a and confirm the exact arl-lab- project before using docker compose -f compose.yaml -p PROJECT --profile single down --volumes. Avoid global cleanup commands.

## Review workflow

The bundled course records a project review of the answer keys, written grading criteria, lessons and supporting sources. The documentation-only questions cover column-oriented analytics, the meaning of OLAP and Keeper peer compatibility. A lab observation applies within its recorded version, topology and workload. The review flag does not certify performance or production suitability.

For the archived runs, the 156 original content fingerprints matched across the available source snapshots. Early records lack individual item hashes, so the exact checkout that produced each older result cannot be established from the JSON alone. Preserve that qualification when reporting the results.

Each coverage.yaml item uses its permanent question ID or a concept ID with the suffix .lesson. All require a source check and human review. Reference items have no runtime check. Automated checks assert repeatable outcomes. Experimental checks collect observations under recorded conditions. The single profile supports smoke and experiment runs. The distributed suite runs on a separate cluster. Performance cases use a separate single server with bounded test disks. Operations runs the access, integration, recovery and upgrade cases sequentially.

For changed items, inspect the content and experiment links, invalidate previous evidence and update only the affected sha256 values using validate.inventory(validate.COURSE) from Python. The content digest covers the parsed item, including answers, except for the top-level review flag. A separate digest tracks that flag. Reconcile changes to content or evidence links in the plan transition before reusing any older observations. Never mark a concept reviewed from a coverage result. Run the audit again and review the diff.

[ClickHouse release](https://github.com/ClickHouse/ClickHouse/releases/tag/v26.8.81.5-lts) and [Compose profiles](https://docs.docker.com/compose/how-tos/profiles/)

ClickHouse is a registered trademark of ClickHouse, Inc.

## Fundamentals and storage (06D.2)

Use the same virtual environment and local Docker context as above. Run one command at a time. The first command runs all eleven experiments. The rest are alternatives.

```sh
.venv/bin/python validate.py --run
.venv/bin/python validate.py --run fundamentals
.venv/bin/python validate.py --run storage
.venv/bin/python validate.py --experiment replacement
.venv/bin/python validate.py --experiment merges --keep
```

Each run uses one fresh single-node project. Each experiment creates a separate lab_NAME database. SQL is in fundamentals.py and storage.py. The runner uses docker compose exec and the bundled client. It closes standard input for experiment commands, so no shell redirection is needed. No ports are published. Protocol probes use Bash TCP sockets inside the container. Use a local Docker context only.

| Experiment | Evidence |
| --- | --- |
| columns | Logical bytes and row counts for three versus 80 columns |
| queries | MergeTree engine and depot totals |
| ports | Native and HTTP success and mismatched protocols |
| parts | One, two and twelve populated months |
| ordering | Within-part sequence using physical offsets |
| pruning | Fixed and adaptive granules plus three index plans |
| batching | 100, ten and one synchronous requests |
| merges | Natural consolidation observed separately from forced consolidation |
| replacement | Version 7 wins even though version 6 arrives later |
| update | Mutation completion, non-key update and rejected key changes |
| delete | Visibility and remaining row totals for two delete mechanisms |

Inspect reports/results.md for SQL, observations and checks or reports/results.json for structured evidence. Read statements in order within the named database. Results are replaced on each experiment invocation. Copy reports before rerunning. Coverage remains a planning inventory. Historical evidence never changes review flags.

The merge experiment starts with eight one-row parts in each of two partitions. After resuming merges, it samples active parts, merged parts, row totals and running merges for up to 60 seconds. A fast merge can finish between samples. A drop in active parts and a positive merge level with all 16 rows present establish completion before `OPTIMIZE TABLE bulk FINAL`. The final checks require two active merged parts and eight rows per partition with an ID sum of 28 each.

Failed assertions, inconclusive observations and runtime errors give a nonzero exit. A missing natural merge within the polling window is inconclusive even if forced consolidation works. Query durations and memory are observations only. The delete check verifies logical results. It does not prove physical erasure.

With --keep, the project and data remain until you execute the printed cleanup command. Use the printed Compose prefix followed by exec single clickhouse-client to inspect it. The default run requests cleanup even after errors. Distributed runs have separate reports and a separate Compose project.


## Distributed architecture (06D.3)

Use a trusted local Docker Engine with Compose v2, file sharing for this checkout, and permission to manage project networks. The lab intentionally stops its own servers and disconnects individual interfaces. Keep the default internal networks and never expose the lab to other users. The containers accept the default lab user without a password. The lab uses synthetic data and publishes no host ports.

The default `--run` and `--run all` still select only the eleven single-node experiments. Start with one case, then run the distributed suite. The standard profile is an alternative. Run one project at a time.

```sh
.venv/bin/python -m unittest -v
.venv/bin/python validate.py --experiment replicas --profile lightweight
.venv/bin/python validate.py --run distributed --profile lightweight
.venv/bin/python validate.py --run distributed --profile standard
```

| Profile | Each of four servers | Each of three Keeper nodes | Total limits |
| --- | --- | --- | --- |
| lightweight (default) | 2.5 GiB, 1 CPU | 512 MiB, 0.5 CPU | 11.5 GiB, 5.5 CPUs |
| standard | 3 GiB, 1.5 CPUs | 512 MiB, 0.5 CPU | 13.5 GiB, 7.5 CPUs |

Allow additional capacity for Docker, the OS and other workloads. CPU caps can share physical cores. The resource snapshots are point-in-time observations. They do not capture peak memory. Check `docker stats` during a run if a host is busy.

### Layout

The runner generates Compose and seven XML files in a unique, ignored `reports/distributed/arl-dist-*/` directory. It uses the pinned server image from compose.yaml for both services, running the Keeper binary on three nodes. ch1 and ch2 share shard 1. ch3 and ch4 share shard 2. Each node has a fresh data volume. Each experiment has its own database. Three internal bridges carry native and HTTP client traffic, advertised part transfers and Keeper traffic. The service aliases keep the selected traffic paths separate. The Python runner uses Compose exec.

Use `--experiment ID` to repeat one row. Every invocation creates a new project.

| ID | Evidence required |
| --- | --- |
| quorum | Client responses on 9181, peer connectivity on 9234, majority writes, minority read-only state and recovery |
| replicas | Keeper paths, replica names, row IDs and checksums across both shards |
| session | Read-only and expired session flags on ch2 during loss of Keeper access, followed by catch-up and a write |
| writes | Successful local acknowledgement, rejected two-copy quorum and successful quorum after restart |
| transfer | Failed part fetch on the isolated 9009 path while native SQL on 9000 works, followed by queue recovery |
| ddl | Local table scope, cluster-wide creation and alteration, independent local rows |
| timeout | Timed-out DDL, pending entry on ch4 and eventual execution on all four servers |
| routing | Expected cityHash64 placement, exact rows on four replicas and logical totals |
| forwarding | Queued background delivery, foreground failure and reconciled destination rows |
| pruning-shards | A deliberately misplaced ID appears twice without pruning and once with pruning |
| logs | Initial and remote query log entries correlated by initial query ID |
| freshness | Healthy HTTP ping on 8123 alongside stale rows, then equal data |
| latency | Server median and nearest-rank p95 during baseline, concurrent requests, outage and recovery |
| topology | Strict reads with one replica per shard, failure with a whole shard unavailable and successful recovery |
| rename | Stable and name-derived paths with observed rename protection or metadata reload behaviour |

The quorum and session cases wait for a read-only replica before attempting a write. Each of those two probes uses `insert_keeper_max_retries=0` so it tests a single attempt during the outage. Normal writes keep their original retry policy. The report records the session defaults, probe SQL, query ID, elapsed time and any server error. Only an expected server rejection counts. A client timeout remains an error. After recovery, both replicas must contain exactly the acknowledged IDs.

### Review and cleanup

The printed evidence directory contains results.md and results.json, separate from the single-node files. Inspect the SQL and host, observations, assertions, failure reasons, recovery and cleanup. Diagnostics on failures can include container log excerpts. Review them before sharing. A successful run requires passing cases and health checks. Incomplete evidence produces a nonzero exit. An unsuccessful recovery stops subsequent experiments. Latency is descriptive and carries no speed threshold. The coverage audit and review flags remain independent.

Default cleanup requests removal of this project's containers, networks and volumes. For inspection, `--keep` leaves the project and prints its cleanup command. If interrupted, verify the project name in `docker compose ls -a` and use the generated configuration. Replace PROJECT with the exact arl-dist- name from that run.

```sh
docker compose -p PROJECT -f reports/distributed/PROJECT/compose.yaml down --volumes
```

Keep the generated directory until cleanup completes. Do not use a global prune command.

## Performance and troubleshooting

This opt-in lab starts one disposable ClickHouse server on an internal network with no published ports. Use a local Docker context. Choose one profile and run the suite by itself. The default is lightweight. Bare `--run` and `--run all` still run the original single-node cases only.

| Profile | Container ceiling | Rows | Workload clients | Hot / cold tmpfs | Suggested free disk |
| --- | --- | ---: | ---: | --- | --- |
| lightweight | 3 GiB, 2 CPUs | 1 million | 2 | 128 / 256 MiB | 10 GiB |
| standard | 6 GiB, 4 CPUs | 10 million | 4 | 256 / 512 MiB | 15 GiB |

Check free space on both the host and Docker's storage location. The host warning is advisory. Docker memory also covers the temporary filesystems. Database volumes, logs and external aggregation still use disk. The spill query allows up to 768 MiB of temporary data on lightweight and 1536 MiB on standard. Leave room for other applications.

```sh
.venv/bin/python validate.py --experiment dashboard --profile lightweight
.venv/bin/python validate.py --run performance --profile lightweight
```

On a larger host, run `.venv/bin/python validate.py --run performance --profile standard`. To isolate a case, replace `dashboard` with its ID below.

| ID | Evidence |
| --- | --- |
| metrics | HTTP ping, live concurrency, SELECT counter deltas and periodic OS samples |
| dashboard | Local dashboard HTML and chart definitions |
| history | Recorded metric windows survive a server restart while a cumulative counter resets |
| threads | Limited reads and grouped scans under different thread caps, pipelines and normalized hashes |
| cpu | Latency and CPU across baseline, overlapping load, capped load and recovery |
| limits | Query, user and server ceilings, concurrent requests and a user-level rejection on one server |
| processes | Live memory and peak samples compared with the completed query log |
| spill | Query memory error, equivalent external aggregation and recorded spill events |
| policy | Manual volume move and inactive parts retained by a reader during a merge |
| space | Capacity, fallback placement, refusal when no volume qualifies and automatic movement |
| tiering | Young, expired, mixed and deferred TTL placement by part |

The pressure fixture verifies both mount types, sizes and ClickHouse disk paths before writing a bounded file on the hot tmpfs. The runner removes that file in a finally block. Keep the generated mounts unchanged. The server restart takes place before any storage fixtures are created.

Read `summary.md`, `results.md` and `results.json` under the printed `reports/performance/arl-perf-*` directory. The summary gives sample counts, median and nearest-rank p95. Compare windows within a run. There is no fixed speedup target. Container snapshots can miss peaks. Single-server memory observations do not establish cluster-wide limits. An inconclusive case exits nonzero. Failed recovery stops the suite. Review diagnostic logs before sharing.

Normal cleanup removes the project and volumes. With `--keep`, use the printed cleanup command. After an interruption, confirm the exact project using `docker compose ls -a` and replace both occurrences of PROJECT below.

```sh
docker compose -p PROJECT -f reports/performance/PROJECT/compose.yaml down --volumes
```

## Operations and reliability

Use a local Docker Engine with Linux containers and Compose v2 on macOS or Linux. Run one suite at a time. No external database, broker, bucket or credentials are needed. The first run downloads any missing images. Use the following commands from `validation/clickhouse`.

```sh
.venv/bin/python -m unittest -v
.venv/bin/python validate.py
.venv/bin/python validate.py --run operations --profile lightweight
```

The default operations profile is lightweight. The original `--run` and `--run all` commands still select the first single-server suite. Substitute any group below for `operations` or use `--experiment` with a single ID.

| Group | IDs in execution order | Evidence |
| --- | --- | --- |
| access | roles, quotas, grants, policies, async | Active roles and revocation, separate budgets, settings limits, delegation, row policy overlap, buffered parts and a flush error |
| postgres | postgres | Remote writes, a joined report, local snapshot, source interruption and refresh |
| object-storage | s3, queue | Parquet preview and checksum, ordered and unordered S3Queue, late and overwritten keys across a restart |
| streaming | kafka | 10,000 unique events, one partition, interrupted consumption, committed offsets, lag and explicit replay |
| recovery | backup, restore | Approved backup disk, rejected destination, sibling incrementals, temporarily missing base, exact data and recovery timing |
| upgrades | config, versions, rolling, mismatch | Server fragments, version change, recovery on clean storage, rolling quorum checks and mixed-version fetch failure |

Each ID gets its own generated Compose project. No host ports are published. Services use internal bridges. The runner generates temporary passwords, redacts them from evidence and uses Compose environment substitution. Inspect local diagnostics before sharing. The projects are for trusted local development. Do not supply production data or run against a remote engine.

| Profile | Most containers | Largest combined memory limit | Most CPUs | Suggested free disk |
| --- | ---: | ---: | ---: | ---: |
| lightweight | 3 | 4 GiB | 3 | 15 to 20 GiB |
| standard | 6 | 9 GiB | 6 | 25 to 30 GiB |

Preflight checks the selected cases against the Docker engine architecture, CPU and memory, allowing 512 MiB beyond the combined limits. It checks the host evidence filesystem, warns below the suggested range and stops below 5 GiB. Check Docker Desktop storage separately. Resource samples and disk usage are snapshots. Cached images remain after cleanup.

The suite uses the existing ClickHouse server and Keeper image. Upgrade cases start the server on 26.3.89.7 and move to 26.8.81.5. Keeper stays at the target version. See `ops_environment.py` for the pinned PostgreSQL, MinIO and Apache Kafka images. The runner checks Linux arm64 or amd64 images before startup.

Lightweight uses two replicas and one Keeper. With one replica down, a two-acknowledgement insert must be rejected. A separate write with quorum disabled seeds catch-up. Standard uses three replicas and three Keepers and requires the quorum write to succeed with two replicas online. Repeat both cases on a larger machine for the three-replica scenario.

```sh
.venv/bin/python validate.py --experiment rolling --profile standard
.venv/bin/python validate.py --experiment mismatch --profile standard
```

The runner directs traffic explicitly. There is no external load balancer. The mismatch case isolates one replica's part-transfer network while preserving Keeper connectivity. It pauses on a recorded fetch error and divergent reads, then checks catch-up before advancing. A live checksum mismatch is not required. The configuration case replaces the image while retaining a fragment, without invoking a host package manager. The versions case restores a pre-upgrade backup on a clean older data volume. It never starts the old binary against the upgraded store. Separate local backup volumes share one host failure domain. Treat disaster recovery targets, other version pairs and production rollout decisions as separate reviews.

### Evidence and cleanup

Read `summary.md`, `results.json` and `results.md` under the printed `reports/operations/arl-ops-*` directory. Reports checkpoint after each case. Review the SQL, expected negative outcomes, offsets, query results, resource samples, recovery and cleanup. A failed or inconclusive check causes a nonzero exit. The next case can start only after successful recovery and cleanup. Startup, recovery or cleanup failure stops the run. Operations rejects `--keep`. Retrying a group or ID creates a new evidence directory.

After an interruption use `docker compose ls -a` and verify the exact project and case before removing anything. Replace RUN with the printed run name and CASE with the single experiment ID in all positions.

```sh
docker compose -p RUN-CASE -f reports/operations/RUN/CASE/compose.yaml down --volumes
```

Technical references include [access management](https://clickhouse.com/docs/operations/access-rights), [S3Queue](https://clickhouse.com/docs/engines/table-engines/integrations/s3queue), [Kafka](https://clickhouse.com/docs/engines/table-engines/integrations/kafka), [backup and restore](https://clickhouse.com/docs/operations/backup) and [server upgrades](https://clickhouse.com/docs/guides/oss/update).

### Operations troubleshooting

If the pinned MinIO pull reports a repository denial or missing manifest, the runner records the failure and tries the pinned [SeaweedFS](https://github.com/seaweedfs/seaweedfs) image in mini mode on the same internal network. Check the image recorded in each run. The two providers use the same CPU and memory limits. Before either S3 case, ClickHouse must write and read a signed CSV probe outside the Parquet input pattern. An unrelated pull error still stops setup.

The backup case uses a single server-side insert with a query ID and checks the added row before creating the incremental. A timeout remains an error and does not retry the insert. For the versions case, Compose can leave the original volume after the switch to a clean data store. After normal teardown the runner checks the exact current project name, original volume key, ownership labels and container references before removing that one unused volume without force. It then rechecks the project. Earlier runs are never swept.
