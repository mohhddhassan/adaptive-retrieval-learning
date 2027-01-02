# Architecture

ARL separates course material from the code that selects questions, grades answers and schedules reviews.

## Request flow

1. On startup, [the content loader](server/src/content.ts) reads the curriculum and question files for each course. It refreshes the course tables in SQLite and leaves progress and attempt records in place.
2. [The React app](web/src/App.tsx) opens the first course returned by the API. The map shows available concepts, due dates and estimated memory strength.
3. [The Express routes](server/src/app.ts) forward requests to [the learning engine](server/src/engine.ts). The engine selects a lesson or review and sends the question without its answer key.
4. [The grader](server/src/grader.ts) scores the response. [The scheduler](server/src/scheduler.ts) calculates the next interval. The engine stores the attempt and updated progress, then returns feedback.

Bun serves the API and the built React app from `web/dist` at `HOST` and `PORT` (default `127.0.0.1:39781`). Both Bun and Vite read the root `.env`. The [host parser](shared/host.ts) accepts a plain IPv4 or IPv6 address. Missing, blank and `localhost` values select `127.0.0.1`. Set the port separately.

Vite listens on `127.0.0.1` and `DEV_WEB_PORT` (default `39780`). Its `/api` proxy uses the API address, substituting the matching loopback address for wildcard listeners. UI tests verify the loopback binding and use a temporary database and an OS-assigned API port.

## Placement and review

The optional entrance test samples concepts within each session using a binary search over curriculum order. It tries to confirm the highest passing concept with a written question. A confirmed range starts in review and returns in three days. An unconfirmed range starts in learning and is due immediately. Other concepts stay unseen. Placement leaves existing progress intact.

This approach assumes earlier concepts are familiar if a later one is familiar. The result is an estimate for the range.

The regular queue puts due reviews first, ordered by estimated forgetting risk. The scheduler uses an SM-2-style calculation with four grades. A missed answer comes back in ten minutes. Successful reviews increase the interval. The engine prefers multiple choice for the first two successes, written recall for the next two and application questions thereafter. It falls back to available formats and favours the least recently attempted question in the selected format.

A new concept normally unlocks after the previous playable one has been started. A session marked `gate: mastery` requires all earlier playable sessions to be in review before its first concept unlocks. Placement skips gated sessions. The map also lets the learner practise a concept directly.

## Daily allowance

`DAILY_NEW_CAP` sets the initial daily limit across all courses for each learner. The default is three. Zero pauses automatic introductions. Turning the limit off allows unlimited introductions while keeping the unlock order, mastery requirements and review priority. The allowance resets at local midnight on the server. Opening a lesson costs nothing. The first graded answer to an unseen concept counts once, even if the answer is incorrect. The dashboard and queue share this count.

The course map always allows direct study. Answering a question on an unseen concept this way counts towards the same allowance and can take the day's total above the cap. When the limit is enabled, automatic introductions pause at that point until the day changes or the learner increases or disables the limit. Due reviews remain available.

`GET /api/preferences` returns the current switch, saved limit, installation default and today's counts. `remainingToday` is null for unlimited study. The dashboard's `newAvailable` also accounts for which concepts are unlocked in the current course.

`PUT /api/preferences` accepts a boolean `dailyLimitEnabled` and a nonnegative integer `dailyNewCap`. The server saves both values for the current learner, so switching the limit off preserves the number. Sending only `{"reset":true}` removes that override and follows the installation default again. These changes leave attempts, introduction times, placement and review dates intact.

Each progress row keeps its original `introduced_at` and `introduced_via` on reviews, grade corrections and placement retakes. Only `session` introductions count. The first startup with an older database matches the learner, concept and introduction time against first session attempts and completed placement results. Confirmed credits get `placement`. Missing or conflicting history stays `legacy` and consumes no allowance.

## Grading and data

Multiple choice is graded locally. Written answers use a list of key points. By default, learners compare their answers with those points and assign a score. An optional [provider adapter](server/src/llm.ts) can identify covered points and supply feedback. A learner can correct the latest AI grade for a concept and the engine recalculates the schedule.

An AI grade must include a `covered` array of distinct, one-based integers within the list of key points. Feedback is optional and must be text if supplied. An empty array earns zero. If the response is malformed, the app asks the learner to self-grade. Until a valid grade arrives, the attempt, daily count, review schedule and entrance test position stay unchanged.

The API accepts a zero-based choice index or an explicit `null` for "I don't know". Written responses require text. Self-grades and corrections use the numeric values `0`, `0.5` or `1`.

The [SQLite schema](server/src/db.ts) groups the data by purpose.

| Tables | Contents |
| --- | --- |
| `courses`, `concepts`, `questions` | Course definitions loaded from YAML |
| `user_preferences` | Optional daily limit and switch for each learner |
| `placement_runs` | Entrance test state and results |
| `attempts` | Responses, grades and the previous state used for corrections |
| `concept_state` | Per-learner review status, intervals, repetitions, lapses and due dates |

The web app sends the fixed user ID `local`. The API uses the ID to group progress. It provides no authentication or access control.

## Course format

Start with [the ClickHouse® database curriculum](courses/clickhouse/curriculum.yaml) and [a complete concept](courses/clickhouse/content/clickhouse.introduction.yaml).

- Each course has a `courses/<id>/curriculum.yaml` file with a course ID, title and ordered sessions.
- Each topic without subtopics and each leaf subtopic defines one concept. Its permanent ID joins the course ID to the leaf ID. For example, `clickhouse` and `mergetree.storage` form `clickhouse.mergetree.storage`. Section IDs, parent topics, titles, filenames and positions do not enter the key.
- A concept file under `content/` contains an optional lesson and a list of questions. Each question has a local ID, type, difficulty, prompt, review flag and source link.
- Multiple choice uses `options` and a zero-based `answer`. The loader shuffles the options deterministically unless `shuffle: false` is set. Written and application questions use `key_points`.
- Each option and grading point must be a nonempty string. Quote numeric labels such as `"9009"` and entries such as `"Before: check the logs"`. Duplicate checks ignore letter case and extra whitespace.
- Set `reviewed` explicitly to the boolean `true` or `false` on each lesson and question. Use an absolute HTTP or HTTPS URL for each question's `source_url` and each entry in a lesson's `source_urls`. A lesson can also use one `source_url`.

Use letters A-Z or a-z, digits, underscores and hyphens in course and question IDs. A leaf ID can also join several such keys with dots. Course IDs must be unique, leaf IDs must be unique within their course and local question IDs must be unique within their concept. Set `concept` in each content file to the full concept ID. Only one file may supply content for a concept.

For example, the local key `q1` always identifies `clickhouse.introduction.q1`, even when the question moves down the list. Never renumber questions or change an ID when moving or renaming a lesson. Use a new ID for a different learning objective. Multiple courses may reuse a leaf ID. The UI opens the first course by title.

### Starting with permanent IDs

ARL uses `data/learning.db` for the new curriculum. The previous default path `data/arl.db` redirects to the new path without copying, modifying or deleting the old database. A custom database with section-based ClickHouse IDs stops startup before content sync. Choose a new `DB_PATH` in `.env` and restart. Later restarts reuse the new file and retain its progress.

## Database upgrades and recovery

On startup ARL checks SQLite's `user_version`. Version 0 covers the unversioned release. Version 1 establishes the earlier catalogue and quota fields. Version 2 adds assessment storage. New databases start at the current version. Opening an unsupported newer version stops startup.

Before upgrading an existing database, ARL holds a write reservation and uses a second connection to create a consistent snapshot with SQLite's `VACUUM INTO`. The snapshot includes committed changes in the write-ahead log. The server checks integrity and foreign keys before publishing the file. A backup failure stops the upgrade. Schema changes, backfills and version changes share one transaction. A failed migration rolls back and leaves its verified snapshot available.

The default destination is `data/backups/`. A custom `DB_PATH` uses a sibling `backups/` directory. Keep enough free space for the snapshot and migration. Use a local filesystem that supports hard links, with a writable, private backup directory. The server logs the backup path and keeps three snapshots per database after a successful upgrade. Ordinary restarts and fresh databases skip backups. These snapshots contain learner data. Keep them private and maintain a separate copy for disk failure.

To recover, stop the server, keep the original database and its WAL files together, and copy a verified backup to a **new, unused** database filename. Set `DB_PATH` to that copy. Start the compatible app version and check progress. Opening the copy in a newer version will attempt its upgrade again.

### Assessment history

The database version and the assessment algorithm version are independent. The current entrance test still writes version 1 section estimates. Earlier JSON in `placement_runs` is retained. Older answers keep null run and step fields. New placement answers record their run and step in the same transaction as the saved question or final credits.

Version 2 assessments can store one initial result per run and concept in `placement_results`. An unassessed concept has no result. A later follow-up can resolve a familiar concept without rewriting its initial level. Run references use foreign keys. Course and question relationships are checked at insertion because catalogue synchronisation replaces rows. The assessment UI and scoring remain unchanged.

## Reviewing a concept

Run `bun run review` to validate the content files and see outstanding drafts. The report shows reviewed and total counts for questions and lessons separately. The local report and CI summary count multiple-choice questions where the correct answer is longer than every alternative. This is a review prompt. It does not block CI or change a score.

Inspect a concept and compare its lesson, choices, explanations and grading criteria with the linked sources. Validation checks URL syntax. Reviewers still need to confirm that each source supports the claim.

```sh
bun run review show clickhouse.introduction
```

When revising content, reset the affected review flags to false and revisit the source and experiment links. After checking the entire file, run `bun run review mark clickhouse.introduction`. This updates every review flag in that file. Restart the server to reload the course. Setting `ALLOW_UNREVIEWED=false` excludes draft questions. Check the lesson before marking any of its questions as reviewed, since the question filter does not independently hide the lesson.

Keep the source links with each lesson and question. Record the creator, original work, license and changes for any adapted material in [Attributions](ATTRIBUTIONS.md). See the [course license](courses/clickhouse/LICENSE.md) for the bundled material.

ClickHouse is a registered trademark of ClickHouse, Inc. [https://clickhouse.com/](https://clickhouse.com/)
