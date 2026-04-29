# Coding Assistant Orchestrator

A local-first coding agent backend that routes user requests to an Ollama-hosted model, parses structured tool actions, and executes sandboxed file operations inside a repository.

The current implementation includes the core agent loop, confirmation gating for destructive writes, dry-run patch previews, isolated patch application in a Git worktree, crash recovery, integration tests, and container support.

## What This Project Is For

There is no shortage of open-source local AI agents or coding assistants. This project is not trying to replace them.

This repository is meant for education: to understand how agentic AI works, how an AI coding assistant is structured, and how to build your own local coding assistant step by step.

The emphasis is on learning the moving parts clearly:
- how a user request is turned into a model prompt
- how a model response is constrained into a structured action
- how tool execution is validated and sandboxed
- how destructive operations are gated with confirmation
- how logging, retries, recovery, and tests make the system usable

If you want a production-grade assistant today, there are stronger open-source options to study or adopt directly. If you want to learn how one works by building it, this project is a good foundation.

## Learning Goals

This project is useful if you want to learn:
- how to wire a local LLM into an application using Ollama
- how to design a small agent loop around structured tool calls
- how to implement file access safely inside a repository boundary
- how to preview and apply code changes with Git isolation
- how to test agent behavior at the parser, orchestrator, and HTTP levels
- how to evolve a toy assistant into a more capable coding agent over time

## Current Capabilities

- FastAPI service for user requests
- Ollama integration with configurable endpoint, model, timeout, and retries
- Structured `ASSISTANT_ACTION` parsing and validation
- Safe `read_file` execution limited to `repo_root`
- `write_file` support for repo-local file creation and overwrite
- `write_patch` dry-run preview with changed-file extraction and hunk preview
- `write_patch` apply flow in an isolated Git worktree with backups
- build and test gate before successful patch application
- `CONFIRM:<request_id>` workflow for destructive writes
- persisted pending confirmations and idempotent replay
- action audit logging and tool-run logs
- recovery endpoint for unfinished requests
- unit and integration tests
- Dockerfile and CI workflow

## Choosing a Local Model

For learning and experimentation, raw benchmark quality is not enough. The model also needs reasonable agentic behavior:
- it should follow a strict output schema reliably
- it should pick the correct tool for the task
- it should produce stable, low-drift action payloads
- it should tolerate long prompts containing code and instructions
- ideally it should behave well in tool-calling or function-calling style workflows

This project currently defaults to `gemma4:e4b`.

## Why `gemma4:e4b` Is a Good Default for Laptop Development

`gemma4:e4b` is a pragmatic local default because it balances capability and footprint well for agent-style coding workflows:
- small enough to run comfortably on a laptop compared with larger coding models
- good enough at instruction following to emit structured action JSON consistently
- responsive enough for iterative local development loops
- strong enough to handle simple repo reads, file generation, and patch-oriented tasks
- easy to run with Ollama without extra infrastructure

It is not the final word in model quality. If you switch to a stronger local model with better tool-calling behavior, you can do so by changing `OLLAMA_MODEL`.

Good candidates for experimentation are models that are explicitly tuned for coding, tool use, or function calling, provided they fit your machine and behave reliably with structured outputs.

For this repository, the right model is the one that helps you observe agent behavior clearly. A smaller, responsive local model is often better for learning than a much larger model that is slower or harder to run repeatedly during development.

## How the Assistant Works

At a high level, the assistant follows this loop:

1. Receive a user request over HTTP.
2. Build a prompt with system instructions and examples.
3. Send the prompt to a local Ollama model.
4. Parse the model output into a structured action.
5. Validate the requested file access against the repository boundary.
6. Execute the allowed tool.
7. Log the action and return the result.
8. Require explicit confirmation before destructive writes are applied.

This structure is intentionally simple so the architecture is easy to inspect and extend.

## Repository Layout

```text
.
├── .github/workflows/ci.yml
├── Dockerfile
├── README.md
├── data/sample_repo
├── orchestrator
│   ├── action_parser.py
│   ├── main.py
│   ├── model_client.py
│   ├── orchestrator.py
│   ├── prompt_templates.py
│   ├── recovery.py
│   ├── tools/read_write.py
│   └── validator.py
├── requirements.txt
└── tests
    ├── integration
    └── unit
```

## Requirements

- Python 3.9 or newer
- pip
- Git
- Ollama
- a local Ollama model, default `gemma4:e4b`
- a C compiler if you want to compile generated C examples locally
- Docker, only if you want to run the container image

## macOS Setup

Install the required software:

```bash
xcode-select --install
brew install python git ollama
```

Verify the tools are available:

```bash
python3 --version
pip3 --version
git --version
ollama --version
cc --version
```

## Quick Start

1. Start Ollama.
2. Pull the default model.
3. Create a virtual environment.
4. Install Python dependencies.
5. Start the API.

Start Ollama:

```bash
ollama serve
```

Pull the default model in another terminal:

```bash
ollama pull gemma4:e4b
```

Install Python dependencies:

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install --upgrade pip
pip install -r requirements.txt
```

Check that Ollama can answer locally:

```bash
curl -s http://localhost:11434/api/generate \
  -d '{"model":"gemma4:e4b","prompt":"reply with OK","stream":false}'
```

Run the API:

```bash
uvicorn orchestrator.main:app --host 127.0.0.1 --port 8000
```

Health check:

```bash
curl -s http://127.0.0.1:8000/health
```

Once the API is running, the fastest way to understand the system is to send a request, inspect the returned action provenance, then read the corresponding implementation files in `orchestrator/`.

## Configuration

Optional environment variables:

- `OLLAMA_ENDPOINT` default `http://localhost:11434/api/generate`
- `OLLAMA_MODEL` default `gemma4:e4b`
- `OLLAMA_TIMEOUT_SECONDS` default `60`
- `OLLAMA_RETRIES` default `2`

Example:

```bash
export OLLAMA_ENDPOINT=http://localhost:11434/api/generate
export OLLAMA_MODEL=gemma4:e4b
export OLLAMA_TIMEOUT_SECONDS=60
export OLLAMA_RETRIES=2
uvicorn orchestrator.main:app --host 127.0.0.1 --port 8000
```

## Example Request

Read a file:

```bash
curl -s http://127.0.0.1:8000/request \
  -H 'Content-Type: application/json' \
  -d '{
    "user_text":"Show me first 5 lines of TASK.md",
    "repo_root":"/absolute/path/to/coding-agent",
    "user_id":"dev01"
  }'
```

Generate a C file through the agent:

```bash
curl -s http://127.0.0.1:8000/request \
  -H 'Content-Type: application/json' \
  -d '{
    "user_text":"You are my coding assistant. Implement a c program to print hello world on the screen. Make sure its color is green. Target file path: ./output/greet.c",
    "repo_root":"/absolute/path/to/coding-agent",
    "user_id":"dev01"
  }'
cc output/greet.c -o /tmp/greet
/tmp/greet
```

Captured output may not display ANSI colors, but the program should compile and emit the expected escape codes.

## Suggested Learning Path

If you want to use this repository as a learning project, this order works well:

1. Read `orchestrator/main.py` and `orchestrator/orchestrator.py` to understand the request flow.
2. Read `orchestrator/prompt_templates.py` and `orchestrator/action_parser.py` to understand how structured actions are produced and parsed.
3. Read `orchestrator/validator.py` and `orchestrator/tools/read_write.py` to understand safety boundaries.
4. Run the unit tests to see the core behaviors in isolation.
5. Run the HTTP integration tests to see the full request path.
6. Modify the prompt or add a new tool to observe how the agent behavior changes.

This project is intentionally small enough that you can trace the full control flow without needing a large framework.

## Build and Test

There is no separate build step for the Python service.

Use the normal development verification path:

```bash
pytest -q
uvicorn orchestrator.main:app --host 127.0.0.1 --port 8000
```

Integration tests are included in the same `pytest` invocation.

If your goal is learning, read the tests as documentation. They show the expected behavior of the parser, confirmation flow, tool execution, and recovery logic.

## Run With Docker

Build the image:

```bash
docker build -t coding-assistant .
```

Run the container:

```bash
docker run --rm -p 8000:8000 coding-assistant
```

If Ollama is running on the host, point the container at the host endpoint. On macOS Docker Desktop:

```bash
docker run --rm -p 8000:8000 \
  -e OLLAMA_ENDPOINT=http://host.docker.internal:11434/api/generate \
  coding-assistant
```

## Recovery and Safety Notes

- `GET /recovery/unfinished` returns request IDs whose latest logged status is `started`
- destructive writes require explicit `CONFIRM:<request_id>` before apply
- patch apply requires `repo_root` to be a Git repository
- patch apply runs in an isolated assistant worktree and returns commit metadata
- pending confirmations are persisted in `orchestrator/logs/pending_confirmations.json`
- completed confirmations are cached in `orchestrator/logs/completed_confirmations.json`

These guardrails are part of the learning value of the project. A useful coding assistant is not just a model call. It also needs explicit boundaries, confirmation points, and operational recovery.

## Suggested Incremental Git Workflow

This repository currently includes local planning files that should not be part of the published project history. Keep `TASK.md` and `Completed_tasks.md` out of commits.

Initialize Git and set the local commit identity:

```bash
git init
git config user.email sanjaypingal@gmail.com
git config user.name "Sanjay Pingal"
printf 'TASK.md\nCompleted_tasks.md\n' >> .git/info/exclude
```

Recommended commit sequence:

1. Project bootstrap.

```bash
git add .github .gitignore Dockerfile requirements.txt README.md
git commit -m "chore: add packaging and project documentation"
```

2. Core orchestration pipeline.

```bash
git add orchestrator/__init__.py orchestrator/main.py orchestrator/model_client.py orchestrator/prompt_templates.py orchestrator/action_parser.py orchestrator/validator.py orchestrator/orchestrator.py orchestrator/recovery.py
git commit -m "feat: add orchestrator request and recovery pipeline"
```

3. Tool execution layer.

```bash
git add orchestrator/tools
git commit -m "feat: add sandboxed read write and patch tooling"
```

4. Tests and sample input repo.

```bash
git add tests data
git commit -m "test: add unit integration and sample repo coverage"
```

Before each commit, confirm that no markdown files other than `README.md` are staged:

```bash
git diff --cached --name-only
```

When the history is ready, publish it:

```bash
git remote add origin <your-github-repo-url>
git branch -M main
git push -u origin main
```

## Next Improvements

- add a multi-step planner instead of single-action execution
- add shell execution with policy controls and approval gates
- add symbol-aware code search and retrieval
- add stronger evaluation and benchmark runs for local model selection
- add a richer memory and task state layer

## Educational Scope

This project is best treated as a studyable reference implementation for a local coding assistant.

It is a good fit for:
- learning how to build an agent loop around a local model
- experimenting with prompt design and structured outputs
- understanding the engineering needed around tools, validation, and recovery
- evolving a small assistant into a stronger coding agent in controlled steps

It is not yet a full replacement for mature coding agents with broad tool ecosystems, large-context planning, or advanced IDE integrations.
