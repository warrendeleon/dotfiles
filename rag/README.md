# RAG

Local semantic search over Claude Code conversations, exposed to Claude Code itself via an MCP server. Runs entirely on the laptop. No cloud calls, no telemetry.

The point is to let Claude search past sessions for context ("we discussed X", "remember when") instead of fabricating answers. Embeddings stay on-device; the MCP server is the only thing Claude Code talks to.

## What's in the box

```
rag/
├── src/
│   ├── server.py        FastMCP server. The thing Claude Code calls.
│   ├── indexer.py       Worker loop: pulls jobs off the queue, embeds, writes to ChromaDB.
│   ├── watcher.py       fswatch wrapper. Watches ~/.claude/projects, enqueues changed JSONLs.
│   ├── store.py         ChromaDB wrapper + embedding model detection.
│   ├── queue_db.py      SQLite job queue (queue.db).
│   ├── audit.py         SQLite audit log (audit.db).
│   ├── dashboard.py     Local web dashboard for queue/audit inspection.
│   └── parsers/jsonl.py Claude Code JSONL parser (turns → embeddable chunks).
├── scripts/
│   ├── bulk_index.py    Enqueue a backlog of files (used on first install).
│   ├── sync.sh          Multi-machine sync via rsync to a hub over SSH.
│   └── health_check.py  Smoke test.
├── launchd/
│   ├── com.dotfiles.rag-indexer.plist   KeepAlive worker.
│   ├── com.dotfiles.rag-watcher.plist   KeepAlive fswatch.
│   └── com.dotfiles.rag-sync.plist      Every 5 minutes.
├── config.yaml.template Copied to ~/.rag/config.yaml on first install.
├── pyproject.toml
└── requirements.txt
```

Runtime state lives in `~/.rag/`, not in the repo:

```
~/.rag/
├── config.yaml      User-editable. Embedding model, watch paths, throttling.
├── chromadb/        Vector store.
├── queue.db         Pending and in-flight indexing jobs.
├── audit.db         Action log (log_action tool writes here).
├── sync/            rsync state + manifests for multi-machine sync.
├── logs/            stdout/stderr from the launchd jobs.
├── machine-id       Hostname tag for sync.
├── venv/            Python 3.13 virtualenv (chromadb won't build on 3.14+).
└── start-server.sh  Wrapper Claude Code's MCP config calls.
```

## Data flow

```
Claude Code writes a turn
        ↓
~/.claude/projects/<project>/<session>.jsonl  (changed)
        ↓
fswatch (rag-watcher launchd job)
        ↓
queue.db                                       (job enqueued)
        ↓
indexer worker (rag-indexer launchd job)
        ↓
parsers/jsonl.py                              (extract turns, chunk)
        ↓
embeddings via Ollama (or sentence-transformers, optional)
        ↓
ChromaDB collection "conversations"
        ↓
search() / get_context() served back to Claude Code over MCP
```

Sync is orthogonal: `rag-sync` rsyncs `~/.claude/projects/` to a hub (currently a mini PC, reached on LAN or Tailscale). Other machines pull from the same hub and their watchers pick up the new JSONLs.

## MCP tools

Registered in `~/.claude.json` under `mcpServers.rag`, served by `src/server.py`.

| Tool | Purpose |
|---|---|
| `search(query, n_results=10)` | Hybrid keyword and semantic search over the wiki and past conversations. Returns a compact index: source, snippet, id and token cost per hit. |
| `get_chunks(ids)` | Full text of the hits named by their ids from a `search`. |
| `get_context(topic, n_results=5)` | Full text of the top few hits for a topic, in one call. |
| `log_action(description, files_affected?)` | Append to the audit log. Claude calls this proactively after meaningful work. |
| `index_file(path)` | Manually enqueue a JSONL (debugging / one-offs). |
| `get_indexing_status()` | Queue depth + idle/working state. |
| `get_failed_jobs(limit=20)` | Jobs that errored, with the error type and message. |
| `get_audit_log(since?, limit=20)` | Read back what was logged. |

All eight are surfaced to Claude via the global `CLAUDE.md` so it knows when to reach for them.

## Embedding model selection

Embeddings come from [Ollama](https://ollama.com) by default. `store.py:_detect_embedding_model()` picks the model when `embedding_model` is `auto` or unset, using the same rule as `setup.sh`:

| Hardware | Model |
|---|---|
| Apple Silicon, 32GB RAM or more | `qwen3-embedding:8b` |
| Anything else | `mxbai-embed-large` |

Ollama must be running and the model pulled (`ollama pull qwen3-embedding:8b`). If it is not, `search` and `get_context` return `Search failed: ...` with the cause, which names the model and the `ollama pull` command. When keyword matches exist, they are returned under a note that semantic search is unavailable.

Override by setting `embedding_model` in `~/.rag/config.yaml`. A bare name such as `qwen3-embedding:8b` is an Ollama model. A HuggingFace path such as `Qwen/Qwen3-Embedding-8B` (anything containing `/`) selects the optional sentence-transformers backend, which needs extra packages:

```bash
~/.rag/venv/bin/pip install -e '.[local]'   # from the rag directory: torch and sentence-transformers
```

### Rebuilding the index

Stop the indexer first (`launchctl unload ~/Library/LaunchAgents/com.dotfiles.rag-indexer.plist`) and start it again afterwards. Run the commands from the rag directory with the `~/.rag/venv` Python. Each is safe to interrupt and rerun.

After a change of embedding model or backend, the store refuses to open and the error says so, because vectors from different models cannot be mixed. Re-embed every stored row with the configured model:

```bash
python -m scripts.rebuild_index embedding
```

It copies each stored document and its metadata into new collections, swaps them in, and keeps the old ones as `conversations_previous_embedding` and `wiki_previous_embedding`. It works from the stored text, so turns whose transcript has since been deleted are kept. The keyword index holds only text and needs nothing. Delete the `*_previous_embedding` collections once search looks right.

After a parser change, or to replace turns written by an older parser, rebuild the turns from the transcripts that exist:

```bash
python -m scripts.rebuild_index conversations
```

It parses every transcript on disk, embeds all of its turns, and deletes only that transcript's rows that the parser no longer produces. Rows of a transcript that is no longer on disk are left alone. An interrupted run resumes where it stopped; add `--restart` to begin a new pass.

To drop wiki chunks for pages that no longer exist and re-embed the rest from the pages on disk, run `python -m scripts.index_wiki` (the store has to open first, so do the embedding step before it after a model change).

## Power throttling

The indexer reads two knobs from `config.yaml`:

- `job_delay_seconds`: fixed sleep after every embed. Set to 0 on Low Power energy mode (GPU clock capped, no thermal headroom needed); raise on High Power so a 100W charger can keep up.
- `throttle_delay_seconds`: extra sleep applied reactively when AC is connected but the battery is still discharging.

The worker also pauses below 15% battery and resumes above 20%.

## Setup

`setup.sh` step 28 ("RAG System") handles everything. What it does:

1. Creates `~/.rag/`, copies `config.yaml.template` → `~/.rag/config.yaml` if missing.
2. Builds a Python 3.13 venv at `~/.rag/venv` (pinned because chromadb won't build on 3.14+).
3. `pip install -r requirements.txt` and `pip install -e .` for the rag package.
4. Auto-detects the embedding model and pulls it with Ollama.
5. Installs all three launchd plists, substituting `__HOME__` with the real home path.
6. Writes `~/.rag/start-server.sh` (Claude Code MCP `cwd` is unreliable, so the wrapper does `cd` itself).
7. Registers the MCP server in `~/.claude.json`.
8. Optionally enqueues the last 30 days of conversations via `scripts/bulk_index.py`.

## Operations

Service control:

```bash
launchctl list | grep com.dotfiles.rag
launchctl unload ~/Library/LaunchAgents/com.dotfiles.rag-indexer.plist
launchctl load   ~/Library/LaunchAgents/com.dotfiles.rag-indexer.plist
```

Logs:

```bash
tail -f ~/.rag/logs/indexer.log
tail -f ~/.rag/logs/watcher.log
tail -f ~/.rag/logs/sync.log
```

Queue and DB inspection:

```bash
sqlite3 ~/.rag/queue.db 'SELECT status, COUNT(*) FROM jobs GROUP BY status;'
sqlite3 ~/.rag/audit.db 'SELECT * FROM actions ORDER BY ts DESC LIMIT 20;'
```

Dashboard:

```bash
~/.rag/venv/bin/python -m src.dashboard   # then open the printed URL
```

Manual reindex:

```bash
cd ~/Developer/dotfiles/rag
~/.rag/venv/bin/python scripts/bulk_index.py --recent-days 7
```

Smoke test:

```bash
~/.rag/venv/bin/python scripts/health_check.py
```

## Multi-machine sync

`rag-sync` runs every 5 minutes. It rsyncs `~/.claude/projects/` to one of two SSH hosts (`minipc-lan`, `minipc-tailscale`) under `claude-sync/<machine-id>/`, then pulls down every other machine's tree. The watcher on the receiving side picks up the new JSONLs and indexes them.

A foreign-files manifest at `~/.rag/sync/foreign-files.txt` tracks which JSONLs originated elsewhere so cleanup doesn't nuke local sessions.

## Why not just use a hosted vector DB

- Conversation transcripts contain unredacted secrets, half-formed thoughts, employer code. They don't leave the machine.
- Latency: search is in-process. No network.
- Cost: zero ongoing.
- The whole thing is replaceable. ChromaDB → swap for FAISS or sqlite-vec. MCP is the only interface Claude Code depends on.

## Gotchas

- chromadb fails to build on Python 3.14+. The venv pins 3.13 deliberately.
- Ollama has to be running before the first search or index job. Start it with `brew services start ollama`.
- fswatch must be installed (`brew install fswatch`); the watcher subprocess will exit immediately otherwise.
- The MCP server is registered as a stdio server. Claude Code spawns it, so do not run a long-lived `src.server` process yourself.
- Projects whose directory name ends in `-dotfiles-rag` or contains `summariser-workdir` are excluded from the watcher and from `index_file`, and the `-dotfiles-rag` one from sync, to avoid self-indexing loops.
