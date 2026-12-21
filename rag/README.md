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
├── venv/            Python 3.13 virtualenv (onnxruntime, which chromadb needs, has no wheel for 3.15).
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

Stop the indexer first (`launchctl unload ~/Library/LaunchAgents/com.dotfiles.rag-indexer.plist`) and start it again afterwards. Run the commands from the rag directory with the `~/.rag/venv` Python. Both rebuild commands can be stopped at any point and run again with the same command; what the rerun does is described with each. Run one rebuild command at a time: nothing stops two from running together, and two at once can leave a stray copy that stops the store opening or, if the model was changed in between, collections embedded with two models.

After a change of embedding model or backend, the store refuses to open and the error names both models, because vectors from different models cannot be mixed. The store can only check what a collection records about its embedding: the function and, for Ollama and sentence-transformers, the model. The configured string must equal the recorded one exactly: `mxbai-embed-large` and `mxbai-embed-large:latest`, or two spellings that differ in capital letters, count as different models and are refused. Setting `embedding_model` to the recorded spelling clears that refusal without a re-embed.

A collection that records no model (an older store) cannot be checked, so it opens whatever model is configured, and no model check protects it until its first migration. Keep `embedding_model` unchanged for such a store. To see which collections record a model, run this from the rag directory; it prints each collection's recorded model, or `None` for one that records nothing:

```bash
python -c 'from src.store import DEFAULT_DB_PATH, recorded_model; import chromadb; c = chromadb.PersistentClient(path=str(DEFAULT_DB_PATH)); print({n: recorded_model(c.get_collection(n, embedding_function=None)) for n in ("conversations", "wiki")})'
```

Running the command below on a store that has no `*_previous_embedding` collection re-embeds every row once; the new collections record the model and are checked from then on. Re-embed every stored row with the configured model:

```bash
python -m scripts.rebuild_index embedding
```

It copies each stored document and its metadata into new collections, swaps them in, and keeps the old ones as `conversations_previous_embedding` and `wiki_previous_embedding`. It works from the stored text, so turns whose transcript has since been deleted are kept. The keyword index holds only text and needs nothing.

If the run stops, run the same command again. Rows already copied are not embedded again, a swap left half done is finished, and no row is lost. Until the migration finishes the store refuses to open, so `search` returns `Search failed: ...` naming the unfinished migration, never a partial index. A rerun after it has finished does nothing, unless the configured model has changed since: then it refuses, as described below.

Once search looks right, delete the old collections:

```bash
python -m scripts.rebuild_index drop-previous
```

The rows stay in the migrated collections; only the old vectors go, and with them the way back to the previous model. It refuses while a migration is unfinished. A later change of model, including to another model of the same backend, needs it first: `embedding` refuses to start while a `*_previous_embedding` collection exists, and says so.

A copy that was stopped must be finished with the model it started with. If the configured model is not that one, `embedding` refuses before changing anything. It names each leftover `*_migrating` collection and the model it was started with, and says the original rows are intact. Set `embedding_model` back and run `embedding` again to finish the copy, or abandon it. If the leftover copies were started with different models, no single model finishes them all, so only abandoning applies:

```bash
python -m scripts.rebuild_index discard-unfinished
```

It deletes only the `*_migrating` collections and never runs by itself; the original collections are not touched, and a new `embedding` run then starts again with the configured model. It refuses once the swap has begun, because from then a copy holds rows the live collection does not; finish that with `embedding` and the model it started with. It also refuses, and deletes nothing, when a `*_migrating` copy has no original collection: the copy may hold the only remaining rows, so restore the original from a backup first.

After a parser change, or to replace turns written by an older parser, rebuild the turns from the transcripts that exist:

```bash
python -m scripts.rebuild_index conversations
```

It parses every transcript on disk and embeds all of its turns. Then it deletes, in both indexes, that transcript's rows under ids the parser no longer produces. Rows are matched to the transcript by their `file_path`. Rows stored without `file_path` (an earlier bulk re-embed dropped it) are matched by session id and exact turn id instead, but only when no other transcript on disk has the same file name, as copied subagent transcripts often do. The rebuild keeps:

- the rows of a transcript that is no longer on disk, when no transcript on disk has its file name;
- rows without `file_path` whose file name is shared by several transcripts on disk;
- the rows of a transcript that now parses to no turns.

Turn ids come from the file name alone, so a deleted transcript with the same file name as one on disk shares its ids. The rebuild overwrites the turns they have in common and, among rows stored without `file_path`, deletes the rest.

If the run stops, run it again. Each finished transcript is recorded in `~/.rag/rebuild-conversations.progress` and skipped, and the transcript in progress is rebuilt from the start; until then it can hold some new turns beside its old rows. Add `--restart` to begin a new pass, or `--limit N` to stop after N transcripts.

To drop wiki chunks for pages that no longer exist and re-embed the rest from the pages on disk, run `python -m scripts.index_wiki` (the store has to open first, so do the embedding step before it after a model change).

## Power throttling

The indexer reads two knobs from `config.yaml`:

- `job_delay_seconds`: fixed sleep after every embed. Set to 0 on Low Power energy mode (GPU clock capped, no thermal headroom needed); raise on High Power so a 100W charger can keep up.
- `throttle_delay_seconds`: extra sleep applied reactively when AC is connected but the battery is still discharging.

The worker also pauses below 15% battery and resumes above 20%.

## Setup

`setup.sh` step 28 ("RAG System") handles everything. What it does:

1. Creates `~/.rag/`, copies `config.yaml.template` → `~/.rag/config.yaml` if missing.
2. Builds a Python 3.13 venv at `~/.rag/venv` (the tested version; onnxruntime, which chromadb needs, has no wheel for 3.15).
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

- Install fails on Python 3.15: onnxruntime, which chromadb needs, has no wheel for it. The venv pins 3.13, the tested version.
- Ollama has to be running before the first search or index job. Start it with `brew services start ollama`.
- fswatch must be installed (`brew install fswatch`); the watcher subprocess will exit immediately otherwise.
- The MCP server is registered as a stdio server. Claude Code spawns it, so do not run a long-lived `src.server` process yourself.
- Projects whose directory name ends in `-dotfiles-rag` or contains `summariser-workdir` are excluded from the watcher and from `index_file`, and the `-dotfiles-rag` one from sync, to avoid self-indexing loops.
