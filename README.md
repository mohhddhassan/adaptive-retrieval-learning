<p align="center">
  <img src="assets/brand/arl-icon.svg" width="72" height="72" alt="ARL">
</p>

<h1 align="center">Adaptive Retrieval Learning</h1>

<p align="center">
  <strong>A local study app that schedules reviews based on what you remember.</strong>
</p>

<p align="center">
  <img src="docs/stack.svg" alt="Built with Bun, React, TypeScript and SQLite. App code licensed under MIT.">
  <a href="https://github.com/mohhddhassan/adaptive-retrieval-learning/actions/workflows/ci.yml"><img src="https://github.com/mohhddhassan/adaptive-retrieval-learning/actions/workflows/ci.yml/badge.svg?branch=main" height="22" alt="CI status on main"></a>
</p>

Answer the first question in the [ClickHouse® database course](courses/clickhouse/curriculum.yaml) correctly and ARL brings that concept back in **three days**. Choose **I don't know** and it comes back in **ten minutes**.

<p align="center">
  <a href="docs/screenshots/course-map.png"><img src="docs/screenshots/course-map.png" width="390" alt="ClickHouse course map showing two review dates and the next available lesson"></a>
  <a href="docs/screenshots/answer-feedback.png"><img src="docs/screenshots/answer-feedback.png" width="390" alt="A correct answer, its explanation and the next review in three days"></a>
</p>

## Quick start

With [Bun](https://bun.sh) and [Node.js](https://nodejs.org/) installed, run these commands from the repository root.

```sh
test -f .env || cp .env.example .env
bun run install:all
bun run build
bun run start
```

Open [127.0.0.1:39781](http://127.0.0.1:39781) and select **Start today's session**, or take the optional entrance test to find a starting point. The default setup needs no API key or separate database server.

## How a session works

1. **Review what's due.** ARL prioritises the concepts you're most likely to forget.
2. **Learn something new.** Read a [short lesson](docs/screenshots/lesson.png), then answer from memory. As you answer correctly, questions progress from multiple choice to [written answers](docs/screenshots/written-answer.png) and practical scenarios.
3. **Check your answer.** ARL scores multiple choice locally. For written answers, compare your response with the key points and rate how much you covered. Each score sets the next review date.

By default, ARL introduces up to three new concepts per day across all courses. Open **Settings** on the map to change the limit or switch it off for unlimited study. Set it to `0` to keep automatic sessions focused on reviews.

The first graded answer on a new concept counts once, including during manual study. You can always pick a concept directly from the map. Switching the limit back on keeps today's count.

## Courses

The ClickHouse course covers database fundamentals, storage, distributed architecture, performance and operations. A sixth section puts those skills to work in practical scenarios. The course includes 21 reviewed lessons and 135 reviewed questions across 31 concepts, including 10 practical scenarios.

The [validation guide](validation/clickhouse/README.md) maps 132 questions and all 21 lessons to 52 experiments. Three questions rely on documentation alone. Each item links to its sources.

Courses are defined in YAML, separate from the scheduling and grading code. To adapt ARL to another subject, see the [course format](ARCHITECTURE.md#course-format) and [example lesson](courses/clickhouse/content/clickhouse.introduction.yaml). The interface currently opens the first course by title.

## Configuration

ARL is designed for one local learner and has no sign-in. By default only this computer can connect. Edit the root `.env` and restart the server to apply changes. See [the example configuration](.env.example) for all settings.

| Setting | Example default | Purpose |
| --- | --- | --- |
| `HOST` | `127.0.0.1` | Address for the built app and API, including the development API |
| `PORT` | `39781` | Built web app and API, also the API during development |
| `DEV_WEB_PORT` | `39780` | Vite development server only |
| `DAILY_NEW_CAP` | `3` | Default daily limit until you save a preference |
| `ALLOW_UNREVIEWED` | `false` | Set to `true` to preview draft questions |
| `LLM_PROVIDER` | `none` | Self-grade or choose `openai`, `gemini` or `ollama` |
| `DB_PATH` | `data/learning.db` | SQLite database location |

Leave `HOST` unset or blank for local use. To share on a trusted network, set it to a local interface IP or use `0.0.0.0` for all IPv4 interfaces. Open the built app using the computer's LAN address and `PORT`. Anyone who can connect can change your progress and use the configured grader.

Before a database upgrade, ARL saves a checked copy in a `backups/` directory beside the database. It keeps the latest three copies per database. [Backup and recovery](ARCHITECTURE.md#database-upgrades-and-recovery)

Upgrading from the original course? ARL starts fresh in `data/learning.db` and leaves `data/arl.db` untouched. Update `DB_PATH` in your local `.env` to match. If you used a custom path, choose a new file.

If you enable an AI grader, it receives the question, grading criteria and your written answer. You can self-grade if the provider fails.

## Development

Run `bun run dev:server` and `bun run dev:web` in separate terminals, then open [127.0.0.1:39780](http://127.0.0.1:39780). Vite stays on loopback and forwards `/api` to the configured API. Use two different ports and restart both processes after editing `.env`. Tested with Bun 1.5 and Node.js 24.

| Command | Purpose |
| --- | --- |
| `bun run test:all` | Run server and web tests |
| `bun run typecheck` | Check both TypeScript projects |
| `bun run review` | List course material awaiting review |

On pushes and pull requests to `main`, [GitHub Actions](.github/workflows/ci.yml) checks types, runs both test suites, builds the web app and verifies the API and home page. It also checks the [curriculum validation plan](validation/clickhouse/README.md) and evidence tools offline. Live database experiments are optional.

See [Architecture](ARCHITECTURE.md) for the scheduler, data model and content review process.

## Acknowledgements

The course draws on the [ClickHouse documentation](https://clickhouse.com/docs). [Altinity's training outline](https://altinity.com/clickhouse-training/) informed an earlier syllabus. Piotr Wozniak's [SM-2 algorithm](https://super-memory.org/english/ol/sm2.htm) inspired the review scheduler.

ARL is independent. Neither ClickHouse, Inc. nor Altinity sponsors or endorses this project.

## License

ARL's application code is [MIT licensed](LICENSE). See the [course license](courses/clickhouse/LICENSE.md) and [attributions](ATTRIBUTIONS.md) for sources and reuse terms.

ClickHouse is a registered trademark of ClickHouse, Inc. [https://clickhouse.com/](https://clickhouse.com/)
