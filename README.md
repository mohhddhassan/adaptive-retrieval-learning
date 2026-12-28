# Adaptive Retrieval Learning

ARL is a local study app that helps you decide what to practise next. Work through a short lesson, answer a question from memory and see when the concept will come up again.

Courses live in YAML files, separate from the scheduling and grading code. The first course covers **ClickHouse** with 21 core concepts, 10 practical scenarios and 135 questions. The material is still in draft. Each question links to its source so you can check the explanation.

## Run locally

The project uses [Bun](https://bun.sh) for the server and package scripts. The web build and tests also use [Node.js](https://nodejs.org/). Tested with Bun 1.5 and Node.js 24.

From the project root, run the following commands. Skip the first line if you already have a local configuration.

```sh
cp .env.example .env
bun run install:all
bun run build
bun run start
```

Open [localhost:3001](http://localhost:3001). You can start a session immediately or take the optional entrance test. The default setup needs no API key or separate database server.

## How a session works

1. Review concepts that are due, starting with the ones most at risk of being forgotten.
2. Study new concepts in course order. The default daily limit is three.
3. Practise with multiple choice, written answers and scenarios. The question format changes as you build a streak of successful answers.
4. Check your feedback and next review date. You can also pick a concept directly from the course map.

## Settings

Edit `.env` and restart the server to apply changes. See [the example configuration](.env.example) for provider settings and paths.

| Setting | Default in the example | Purpose |
| --- | --- | --- |
| `DAILY_NEW_CAP` | `3` | Limit new concepts in a daily session |
| `ALLOW_UNREVIEWED` | `true` | Include draft questions. Keep this enabled to try the bundled course |
| `LLM_PROVIDER` | `none` | Self-grade written answers or choose `openai`, `gemini` or `ollama` |
| `DB_PATH` | `data/arl.db` | Store answers and progress in SQLite |

ARL is designed for one local learner and has no sign-in. Keep the server on a trusted network. If you enable an AI grader, it receives the question, grading criteria and your written answer. Self-grading is available when the provider fails.

## Development

Run `bun run dev:server` and `bun run dev:web` in separate terminals. Open [localhost:5173](http://localhost:5173) for the development UI.

| Command | Purpose |
| --- | --- |
| `bun run test:all` | Run server and UI tests |
| `bun run typecheck` | Check both TypeScript projects |
| `bun run review` | List course material awaiting review |

See [Architecture](ARCHITECTURE.md) for the learning model, course format and content review process.
