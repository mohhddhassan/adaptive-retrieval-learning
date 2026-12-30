# Architecture

ARL separates course material from the code that selects questions, grades answers and schedules reviews.

## Request flow

1. On startup, [the content loader](server/src/content.ts) reads the curriculum and question files for each course. It refreshes the course tables in SQLite and leaves progress and attempt records in place.
2. [The React app](web/src/App.tsx) opens the first course returned by the API. The map shows available concepts, due dates and estimated memory strength.
3. [The Express routes](server/src/app.ts) forward requests to [the learning engine](server/src/engine.ts). The engine selects a lesson or review and sends the question without its answer key.
4. [The grader](server/src/grader.ts) scores the response. [The scheduler](server/src/scheduler.ts) calculates the next interval. The engine stores the attempt and updated progress, then returns feedback.

Bun runs the API and serves the built React app from `web/dist`. During development Vite proxies `/api` to port 3001.

## Placement and review

The optional entrance test samples concepts within each session using a binary search over curriculum order. It tries to confirm the highest passing concept with a written question. A confirmed range starts in review and returns in three days. An unconfirmed range starts in learning and is due immediately. Other concepts stay unseen. Placement leaves existing progress intact.

This approach assumes earlier concepts are familiar if a later one is familiar. The result is an estimate for the range.

The regular queue puts due reviews first, ordered by estimated forgetting risk. The scheduler uses an SM-2-style calculation with four grades. A missed answer comes back in ten minutes. Successful reviews increase the interval. The engine prefers multiple choice for the first two successes, written recall for the next two and application questions thereafter. It falls back to available formats and favours the least recently attempted question in the selected format.

A new concept normally unlocks after the previous playable one has been started. A session marked `gate: mastery` requires all earlier playable sessions to be in review before its first concept unlocks. Placement skips gated sessions. The map also lets the learner practise a concept directly.

## Daily allowance

`DAILY_NEW_CAP` limits how many new concepts the regular queue offers each learner across all courses. The allowance resets at local midnight on the server. Opening a lesson costs nothing. The first graded answer to an unseen concept counts once, even if the answer is incorrect. The dashboard and queue share this count.

The course map always allows direct study. Answering a question on an unseen concept this way counts towards the same allowance and can take the day's total above the cap. Further automatic introductions pause until the next day. Due reviews remain available.

Each progress row keeps its original `introduced_at` and `introduced_via` on reviews, grade corrections and placement retakes. Only `session` introductions count. The first startup with an older database matches the learner, concept and introduction time against first session attempts and completed placement results. Confirmed credits get `placement`. Missing or conflicting history stays `legacy` and consumes no allowance.

## Grading and data

Multiple choice is graded locally. Written answers use a list of key points. By default, learners compare their answers with those points and assign a score. An optional [provider adapter](server/src/llm.ts) can identify covered points and supply feedback. A learner can correct the latest AI grade for a concept and the engine recalculates the schedule.

The [SQLite schema](server/src/db.ts) groups the data by purpose.

| Tables | Contents |
| --- | --- |
| `courses`, `concepts`, `questions` | Course definitions loaded from YAML |
| `placement_runs` | Entrance test state and results |
| `attempts` | Responses, grades and the previous state used for corrections |
| `concept_state` | Per-learner review status, intervals, repetitions, lapses and due dates |

The web app sends the fixed user ID `local`. The API uses the ID to group progress. It provides no authentication or access control.

## Course format

Start with [the ClickHouse® database curriculum](courses/clickhouse/curriculum.yaml) and [a complete concept](courses/clickhouse/content/s1.what-is-clickhouse.yaml).

- Each course has a `courses/<id>/curriculum.yaml` file with a course ID, title and ordered sessions.
- Each topic or leaf subtopic becomes a concept. Its ID is `session.topic` or `session.topic.subtopic`.
- A concept file under `content/` contains an optional lesson and a list of questions. Each question has a local ID, type, difficulty, prompt, review flag and source link.
- Multiple choice uses `options` and a zero-based `answer`. The loader shuffles the options deterministically unless `shuffle: false` is set. Written and application questions use `key_points`.

Keep IDs stable so progress stays linked to the same material. The loader accepts multiple course folders, but the UI opens only the first course by title. Concept IDs must be unique across courses because the database uses them as global keys.

## Reviewing a concept

Run `bun run review` to see outstanding drafts. Inspect a concept and compare its lesson, choices, explanations and grading criteria with the linked sources.

```sh
bun run review show s1.what-is-clickhouse
```

After checking the entire file, run `bun run review mark s1.what-is-clickhouse`. This updates every review flag in that file. Restart the server to reload the course. Setting `ALLOW_UNREVIEWED=false` excludes draft questions. Check the lesson before marking any of its questions as reviewed, since the question filter does not independently hide the lesson.

Keep the source links with each lesson and question. Record the creator, original work, license and changes for any adapted material in [Attributions](ATTRIBUTIONS.md).

ClickHouse is a registered trademark of ClickHouse, Inc. [https://clickhouse.com/](https://clickhouse.com/)
