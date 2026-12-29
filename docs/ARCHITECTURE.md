# Architecture

Status: **All phases are built.** FastAPI serves the page and the API from one address, http://127.0.0.1:8000.

## The idea in one paragraph

A user submits a public GitHub URL. The backend downloads the repo, cuts its Python files into small pieces called **chunks**, and turns each chunk into an **embedding**: a list of numbers that represents its meaning. Embeddings are made on this computer by a small downloaded model, `BAAI/bge-small-en-v1.5`, and stored in **ChromaDB**, a database that finds items by similarity. For each question, the backend finds the most similar chunks and sends them to a chat model hosted by **Groq**, which answers from them. This is **RAG** (retrieval-augmented generation). Every chunk carries its file path and line range, so each answer can be traced to real code.

## Components

| File | Job | Phase |
|---|---|---|
| `backend/app/config.py` | Read settings and limits from the environment | 1 |
| `backend/app/ingestion.py` | Validate URL, clone, load `.py` files, split with line numbers, load the tokenizer | 1 |
| `backend/app/vector_store.py` | Download and load the embedding model; embed, save, reuse, switch and clean up indexes; run the whole ingestion; search | 2, 3 |
| `backend/app/chat.py` | Rewrite follow-ups, retrieve, fit the token budget, generate, remember | 3 |
| `backend/app/schemas.py` | Shapes of requests and events | 4 |
| `backend/app/main.py` | Routes, SSE streams, Host check, serving the built UI | 4, 7 |
| `frontend/src/lib/sse.js` | Turn a streamed response into events | 5 |
| `frontend/src/composables/useIngest.js` | Ingestion state and requests | 5 |
| `frontend/src/components/RepoForm.vue`, `IngestProgress.vue` | URL form, privacy notice, live progress | 5 |
| `frontend/src/composables/useChat.js` | Chat state, `session_id`, requests | 6 |
| `frontend/src/components/ChatThread.vue`, `ChatMessage.vue`, `ChatInput.vue` | Conversation, safe rendering, message box | 6 |
| `frontend/src/App.vue`, `main.js`, `style.css`, `vite.config.js` | Page layout, startup, styling, development proxy | 5, 6 |

## Ingest flow

```
RepoForm.vue -> useIngest.analyze(url) -> postEvents() in sse.js
  | POST /chatbot {"repo_url"}   (in development, through the Vite proxy on port 5173)
main.py: ingest_events
  | IngestRequest, validate_repo_url(url) -> RepoRef(owner, name, url, repo_id)   [422 if invalid]
  | IngestJobs.start(ref, send)           -> error event if this repo is already being analyzed
  | one worker thread; send() puts its events on a queue, chatbot() streams them
  v
index_repository(ref, store, on_progress, cancel)   runs everything below
temporary_clone_dir(settings)          -> empty folder, always deleted afterwards
clone_repo(url, dest, settings, cancel) -> commit SHA (Git data only, no files checked out)
  | complete index with same SHA and embedding model? -> reuse it -> done
load_token_counter(settings)           -> function that counts tokens; first use downloads the tokenizer
extract_chunks(folder, count_tokens)   -> ExtractResult(chunks, files, skipped); one file at a time:
  | PythonRepoLoader.lazy_load()         -> Document(text, path)
  | split_documents()                    -> chunks(text, path, start_line, end_line)
  | check_chunk_limit()                  -> stop here, before any embedding
the clone is deleted here
load_embedding_model()                 -> first use downloads the model (progress stage)
VectorStore.build_index(chunks)        -> new collection, complete=false
  | _saved_embeddings()                 -> copy unchanged chunks from earlier versions, even unfinished ones
  | per batch of the rest: embed locally -> save -> progress event -> check for cancellation
                                       -> complete=true, then delete the old collection
  v
IngestJobs releases the repo -> done or error event
  | SSE: parseEvents() in sse.js
  v
useIngest state: isRunning, steps, error, repo -> IngestProgress.vue
```

## Chat flow

```
ChatInput.vue -> useChat.send(question) -> postEvents() in sse.js
  | POST /get {"repo_id", "session_id", "message"}
main.py: chat_events validates the body [422] and finds a complete index [404]
  v
ChatService.answer(repo_id, repo, session_id, message)   runs everything below
create_groq_model(settings)            -> stops here if the key is missing
ChatMemory.get(session_id, repo_id)    -> last 4 exchanges
fit_history(history, message)          -> drops the oldest until rewriting and answering both fit
rewrite_question(history, message)     -> standalone question (Groq call; skipped when history is empty)
VectorStore.retrieve(repo_id, question) -> up to k=8 chunks (MMR), best match first
fit_budget(chunks, history)            -> drops oldest history, then lowest-ranked chunks
build_prompt(chunks, history, message) -> code labelled path:start-end
stream_text(model, prompt)             -> token events (Groq call), with retries before the first token
  v
save exchange -> sources event (from chunk metadata) -> done
  | SSE: parseEvents() in sse.js
  v
useChat state: exchanges, isAnswering -> ChatThread.vue -> ChatMessage.vue
  | markdown-it (HTML, links and images off) -> DOMPurify -> page
```

**MMR** (maximal marginal relevance) picks chunks that are relevant but not near-duplicates of each other.

## Route contracts

**SSE** (server-sent events) is a plain HTTP response that stays open while the server writes named events into it.

| Route | Input | Before the stream | Stream |
|---|---|---|---|
| `GET /` | none | Built Vue app, or a "build the frontend first" message | none |
| `POST /chatbot` | `{"repo_url"}` | 422 JSON for invalid input | `progress` {stage, message, current, total}, then `done` {repo_id, files, chunks, skipped} or `error` {message, can_retry, wait_seconds} |
| `POST /get` | `{"repo_id", "session_id", "message"}` | 422 JSON for invalid input, 404 JSON for unknown repo | `token` {text}, then `sources` [{path, start_line, end_line}], then `done`; or `error` {message, can_retry, wait_seconds} |

Problems found after validation, such as a missing Groq key or an ingest already running, are sent as `error` events. The built app's own script and style files are served from `/assets`.

## Design decisions

1. **Our own loader on LangChain's `BaseLoader`.** The ready-made file loaders live in `langchain-community`, which LangChain describes as unmaintained. `BaseLoader` in `langchain-core` is the supported interface and lets us apply the skip rules.
2. **No overlap between chunks.** LangChain finds a chunk's position by searching for its text. With overlap, repeated code can match too early and give wrong line numbers. Without overlap, only whitespace separates one chunk from the next, so the first match is the correct one. Cost: context at a boundary is not repeated.
3. **One worker thread per ingest.** The worker owns the clone and the lock and cleans up both. A browser disconnect only sets a cancel flag, so cleanup cannot be interrupted.
4. **The completion flag is the switch.** Search uses only the newest collection marked complete. If a build fails, its flag was never set and the old index stays in use. Unfinished collections are never searched, but are kept so the next ingest of that repo can continue from them. Startup also deletes folders that Chroma 1.5.9 leaves behind after a collection is deleted.
5. **`repo_id` is a hash of lowercase `owner/repo`.** It stays the same across commits, contains no path characters, and survives a restart.
6. **We enforce the clone timeout ourselves.** GitPython's `kill_after_timeout` is not supported on Windows. We start Git through GitPython, watch the clock and the cancel flag, and stop the whole process tree.
7. **FastAPI's built-in SSE support.** `fastapi.sse` works with POST and sends keep-alive comments, so no extra package is needed.
8. **Chunks are measured with the embedding model's own tokenizer.** A **token** is a word or word piece. The limit is 512, including two markers the model adds. Every chunk is checked again after splitting; if one were ever too long, indexing would stop with an error instead of cutting it. This tokenizer also turns any unbroken run of more than 100 characters into a single "unknown" token, so a character limit applies too. Without it, a huge encoded string would look tiny.
9. **Long questions are embedded in pieces.** A 4,000-character question can exceed 512 tokens. Its pieces are embedded separately and averaged, so the end is not ignored.
10. **We handle Groq retries ourselves.** The `groq` package follows `retry-after` only up to 60 seconds. For longer waits it retries after a few seconds, which would waste requests. We turn its retries off, wait when told 60 seconds or less, and otherwise show when to try again.
11. **Ingestion does not need a Groq key.** Embedding is local, so the key is checked when a question is asked.
12. **The embedding model is loaded safely.** Its version is pinned, only the `safetensors` format (data that cannot contain code) is accepted, and `trust_remote_code` stays off. It is about 133 MB and is kept in Hugging Face's normal cache folder in the user profile, outside this project.

13. **Files are never checked out.** The clone holds only Git's own database, and file contents are read from there. Nothing from the repo is written to disk as a file, so symlinks, path tricks, names Windows cannot store (`aux.py`) and names that differ only by case cannot cause harm or errors.
14. **The chunk limit stops early.** Once the limit is passed, splitting stops and the error estimates the total from file sizes ("about 12,000 chunks"). Counting a huge repo exactly could take many minutes. If the limit is passed on the last file, the count is exact.
15. **Only UTF-8 files are read.** Files in other encodings are skipped and counted.

16. **Chunks are embedded one at a time on a CPU.** This was about a third faster here than 16 at a time (about 3.5 against 2.6 chunks per second, measured twice in the same session), because shorter chunks are not padded. Saving and progress still happen in batches of 16.
17. **The virtual environment is `.venv` in the project root.** Inside `backend/`, one PyTorch file path was one character over Windows' 260-character limit.

18. **The chat service yields the same events the route will send.** `ChatService.answer` produces `token`, `sources` and `done`, so Phase 4 only has to write them to the stream.
19. **Past answers are shortened to 900 characters when sent as history.** Memory keeps them whole. Without this, one long answer would leave no room for a follow-up's history.
20. **Sources list every chunk given to the model,** in order of relevance. The model may cite only some of them.
21. **Groq's address is fixed in code.** The library would otherwise let an environment variable send code to a different server.

22. **MMR is set to favor relevance (0.95, choosing from the best 10).** On 17 questions with known answers over 87 chunks, LangChain's default of 0.5 put the right chunk in the top 5 for 8 questions; this setting did so for 14. This is a small test, not a guarantee. The default is 8 chunks because 16 of the 17 right chunks ranked in the top 8 by similarity. Raising `RETRIEVAL_K` finds more code but uses more of the token budget.

23. **Cleanup is tied to the request, not the stream.** When a browser leaves, FastAPI always finishes the request's dependencies (`ingest_events`, `chat_events`). That is where ingestion is cancelled and the Groq connection is closed. The server notices a closed browser even when no data is moving.
24. **422 replies never repeat the input.** They hold one message: `{"detail": "..."}`. A wrong content type is also a 422, and a wrong Host is a 400.
25. **FastAPI's automatic API pages are turned off,** because they load scripts from other websites.

26. **The last analyzed repo stays selected if a later analysis fails,** so its chat remains usable.
27. **The Vite development server allows no cross-site requests.** The page and the two proxied routes share one address. If Vitest says it "failed to find the runner", the terminal's path starts with a lowercase `c:`; run `cd` to the folder with `C:` and try again.

28. **`useChat` owns the session.** It creates a random `session_id` for each new chat and whenever the `repo_id` changes, so neither the page nor the server's memory can mix two repos. Starting a new chat also aborts the running request, which stops the server's work.
29. **Links and images in answers stay as text.** Repo code can influence the model. An image would contact another website without a click, and a link could hide where it leads.
30. **Only the last question can be retried.** The server does not save failed exchanges, so asking again leaves its history correct.
31. **A follow-up can be answered without the earlier chat in its final prompt.** When the code chunks are large, the budget drops history first. The follow-up still works through its rewritten question, which was made with that history, but a request such as "shorten your last answer" may not.
32. **FastAPI serves only `frontend/dist`.** `GET /` returns `index.html`, and `/assets` returns the script and style files. The page comes with a Content Security Policy: a rule that makes the browser load and contact this server only. No other website can show the page inside its own.
33. **Script files are always labelled as JavaScript.** Python reads file types from the Windows registry, which other programs can change, and browsers refuse scripts with the wrong label.
34. **The prompt fixes the citation style.** In the first live test the model copied our internal excerpt markers into its answer. After the prompt was changed, the next live test had none. Model behavior cannot be guaranteed.
35. **Unchanged chunks are never embedded twice.** The text of a chunk alone decides its embedding, so a build first looks up each text in the saved versions of the same repo and model. No extra hash is stored, so indexes made before this change can be reused too. Cost: old embeddings are read into memory during a build. In a test with 53 chunks, editing one file and moving another's code embedded 2 chunks.
36. **One server per database.** `lock_database` takes an operating system lock on `backend/db/server.lock` before cleanup. The file staying behind is normal; only the lock counts.
37. **Errors say whether trying again can help.** `can_retry` and `wait_seconds` are set where the cause is known, so the page never guesses from the message text. Requests refused with a 4xx status are not offered a retry.

## Groq limits and token budget

Checked in Groq's docs on 2026-12-29. `openai/gpt-oss-120b` is available and is not listed for retirement. OpenAI made the model, but it runs on Groq; nothing is sent to OpenAI.

| Free limit | Value | Meaning here |
|---|---|---|
| Tokens per minute | 8,000 | About one full-size question a minute |
| Tokens per day | 200,000 | About 28 full-size questions |
| Requests per minute | 10 | A follow-up uses two: rewrite and answer |
| Requests per day | 100 | At most 100 first questions or 50 follow-ups |

Limits apply to the whole Groq organization and can differ by account.

Each question must stay under **7,000 tokens in total**:

| Part | Allowance |
|---|---|
| Rewrite answer (follow-ups only) | 300 at most |
| Final answer, including the model's hidden reasoning | 1,500 at most |
| Rewrite prompt, system prompt, question, history and code | Whatever remains. Before rewriting, history is trimmed to leave about 2,400 for code (8 average chunks) |

If the total is too high, the oldest history is dropped first, then the lowest-ranked chunks. Reasoning effort is set to low to save tokens. Token counts for Groq are deliberately high estimates, because the exact counter is an OpenAI package. In the Phase 7 live test, three requests were estimated at 3,945, 424 and 4,045 tokens; Groq counted 2,682, 242 and 2,730.

## Versions checked on 2026-12-29

The backend set resolved together on Python 3.12.4 (134 packages, including indirect ones, none of them OpenAI packages). Each phase installs only the packages it uses.

| Backend | Version | Frontend | Version |
|---|---|---|---|
| fastapi | 0.170.2 | vue | 3.5.48 |
| uvicorn | 0.58.0 | vite | 8.4.6 |
| pydantic / pydantic-settings | 2.14.4 / 2.16.4 | @vitejs/plugin-vue | 6.1.2 |
| GitPython | 3.2.1 | vitest | 5.1.2 |
| langchain-core | 1.9.8 | @vue/test-utils | 2.4.11 |
| langchain-groq / langchain-chroma | 1.2.1 / 1.2.0 | jsdom | **29.1.1** |
| langchain-huggingface / sentence-transformers | 1.3.0 / 6.3.0 | markdown-it | 15.2.2 |
| torch (CPU) / transformers | 2.16.0 / 5.27.1 | dompurify | 3.5.2 |
| langchain-text-splitters / chromadb | 1.2.0 / 1.5.9 | | |
| pytest / httpx | 9.2.0 / 0.29.0 | | |

jsdom is held at 29.1.1 because the newest release (31.3.0) needs Node 22.22.2 or later and this machine has 22.14.0. `@vue/test-utils` is held at 2.4.11 because 2.6.0 brings in packages with the same Node requirement and one more audit warning.

On Windows, the standard PyTorch download is already CPU-only (132 MB). On Linux it includes GPU libraries, so the README gives the CPU-only install command.

Settings: `GROQ_API_KEY`, `GROQ_CHAT_MODEL=openai/gpt-oss-120b`, `EMBEDDING_MODEL=BAAI/bge-small-en-v1.5`.

## How each phase connects

| Phase | Receives | Produces for the next phase | Status |
|---|---|---|---|
| 0 Plan | Requirements | These documents | Done |
| 1 Ingestion | GitHub URL | Chunks with path and line numbers (`extract_chunks`) | Done |
| 2 Index | Chunks | Complete collection for a `repo_id` (`index_repository`, `find_index`) | Done |
| 3 Chat | Question and `repo_id` | `token`, `sources` and `done` events as Python values (`ChatService.answer`) | Done |
| 4 API | `index_repository`, `ChatService.answer` | HTTP routes and SSE events | Done |
| 5 Ingest UI | `POST /chatbot` events | `useIngest().repo`, holding the `repo_id` | Done |
| 6 Chat UI | `POST /get` events | Rendered answer with sources | Done |
| 7 Final | Everything | One address serving UI and API, plus the README | Done |

## Risks to the build

| Risk | Plan |
|---|---|
| `chromadb` 1.5.9 and `orjson` 3.13.0 have published vulnerabilities with no fixed release | See [SECURITY.md](SECURITY.md#known-vulnerable-dependencies). Rechecked in Phase 7: still no fix |
| Windows locks open files and marks Git files read-only, so deleting a clone can fail | Handled in Phase 1: clear the read-only flag and retry |
| Splitting is slow on this computer: about 0.18 MB of code per second, or roughly 30 seconds for 5,000 chunks (measured in Phase 1) | Show progress after each file |
| Test clients buffer streams, which would hide disconnect bugs | Run disconnect tests against a real local Uvicorn server |
| **Local embedding is slow here:** 2 to 3.5 chunks per second in different runs on a 2-core i3-7020U. 500 chunks take about 2.5 to 4 minutes; the 5,000 limit takes about 25 to 40 | Show progress after each batch; unchanged repos are reused at once; lower `MAX_CHUNKS` to refuse large repos sooner |
| Groq's free limits are small | Token budget below; clear messages saying when to try again |
| Answer quality depends on which chunks are retrieved | Show sources, tell the model to admit gaps, make `k` configurable |
