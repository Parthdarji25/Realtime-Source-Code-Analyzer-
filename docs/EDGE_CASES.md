# Edge cases

Status: **All phases built.** An item is "Done" only when its code exists and the named test passes. "P" 8 means improvements made after the first version.

Values in `{braces}` are filled in at run time. "P" is the phase that builds the case.

## Repo

| Case | Expected behavior | User message | Code location | Test name | P | Status |
|---|---|---|---|---|---|---|
| Invalid URL | 422 before any network call | Enter a public GitHub URL such as https://github.com/owner/repo | `ingestion.validate_repo_url` | `test_url_rejected`, `test_route_rejects_local_path` | 1, 4 | Done |
| Missing or private repo | Git fails without asking for, or using, saved credentials. GitHub does not reveal which case it is | Repository not found, or it is private | `ingestion.clone_repo` | `test_clone_missing_or_private` | 1 | Done |
| Empty repo (no commits) | Stop before loading | This repository has no commits | `ingestion.clone_repo` | `test_empty_repo` | 1 | Done |
| No Python files | Stop before embedding | No readable Python files found ({skipped} skipped) | `ingestion.extract_chunks` | `test_no_python_files` | 1 | Done |
| Too many files | Stop before reading them all | Found more than {limit} Python files, which is the limit | `ingestion.PythonRepoLoader` | `test_file_limit` | 1 | Done |
| Too many chunks (default limit 5,000) | Stop before any embedding | This repository has {count} chunks; the limit is {limit}. Says "about" when estimated | `ingestion.check_chunk_limit` | `test_chunk_limit_reports_count_and_limit`, `test_chunk_limit_before_embedding` | 1, 2 | Done |
| Clone timeout | Stop Git and its child processes, delete the clone | Cloning took longer than {seconds} seconds | `ingestion.clone_repo` | `test_clone_timeout` | 1 | Done |
| Network failure | Delete the partial clone | Could not reach GitHub. Check your connection and try again | `ingestion.clone_repo` | `test_clone_network_failure` | 1 | Done |

## Files

| Case | Expected behavior | User message | Code location | Test name | P | Status |
|---|---|---|---|---|---|---|
| Oversized | Skip and count | Included in the skipped count | `ingestion.PythonRepoLoader` | `test_skips_oversized` | 1 | Done |
| Empty | Skip and count | Included in the skipped count | `ingestion.PythonRepoLoader` | `test_skips_empty` | 1 | Done |
| Bad encoding (anything except UTF-8) | Skip and count, never fatal | Included in the skipped count | `ingestion.PythonRepoLoader` | `test_skips_undecodable` | 1 | Done |
| Syntax errors | Index as text; the code is never parsed or run | None | `ingestion.split_documents` | `test_syntax_error_file_is_indexed` | 1 | Done |
| Symlinks | Skip and count, using the file type recorded by Git | Included in the skipped count | `ingestion.PythonRepoLoader` | `test_skips_symlinks` | 1 | Done |
| Very long lines | Split inside the line; each piece keeps that line number | None | `ingestion.split_documents` | `test_long_line_numbers` | 1 | Done |
| Chunk over 512 tokens | Prevented by measuring with the model's tokenizer. If it ever happened, stop with an error, never cut silently | Could not split {path} safely | `ingestion.split_documents` | `test_no_chunk_exceeds_token_limit` | 1 | Done |
| Long unbroken text, such as an encoded image | Limited by characters as well as tokens | None | `ingestion.split_documents` | `test_unbroken_text_is_split` | 1 | Done |
| Line break hidden in a file name | Skip and count, so it cannot fake lines in the prompt | Included in the skipped count | `ingestion.PythonRepoLoader` | `test_skips_path_with_line_break` | 1 | Done |
| Names Windows cannot store, or that differ only by case | Read normally, because files are not checked out | None | `ingestion.PythonRepoLoader` | `test_path_stays_in_clone` | 1 | Done |

## Index

| Case | Expected behavior | User message | Code location | Test name | P | Status |
|---|---|---|---|---|---|---|
| Same repo twice | Clone, see that nothing changed, and reuse the index; no new embeddings or duplicate chunks | Using the existing index | `vector_store.find_reusable` | `test_reingest_reuses_index` | 2 | Done |
| New commit | Build a new index, switch, then delete the old one. Only new or changed chunks are embedded; the rest are copied, with today's line numbers | Reusing {count} unchanged chunks, then normal progress | `vector_store.build_index` | `test_rebuild_on_new_sha`, `test_new_commit_embeds_only_changed_chunks`, `test_reused_index_equals_a_fresh_one` | 2 | Done |
| Changed embedding model | Rebuild; never search with a different model. Until then the repo counts as not indexed | Normal progress | `vector_store.find_index` | `test_rebuild_on_model_change` | 2 | Done |
| Failed rebuild | Previous index stays usable. The finished part is kept for the next try | {reason}. The previous index is still available | `vector_store.index_repository` | `test_failed_rebuild_keeps_old_index`, `test_failed_build_continues` | 2 | Done |
| Crash midway | The unfinished index is never searched. It is kept, and analyzing the repo again continues from it. Leftover clones are removed at the next startup | Reusing {count} unchanged chunks | `vector_store.VectorStore.cleanup` | `test_incomplete_index_ignored_after_restart`, `test_interrupted_analysis_continues`, `test_crash_between_switch_and_delete`, `test_startup_cleans_up_and_keeps_index` | 2, 4 | Done |
| Unfinished index is damaged | Ignore it and embed its chunks again | Normal progress | `vector_store._saved_embeddings` | `test_damaged_unfinished_index_is_ignored` | 8 | Done |
| Unfinished index made with another embedding model | Never reused; removed at startup | None | `vector_store.VectorStore.cleanup` | `test_cleanup_removes_unfinished_index_of_another_model`, `test_other_models_and_repos_are_not_reused` | 8 | Done |
| Two ingests at once | Second one is refused | This repository is already being analyzed. Try again when it finishes | `main.IngestJobs` | `test_concurrent_ingest_rejected` | 4 | Done |
| Disk full | Stop, clean up, keep the old index | The disk is full. Free some space and try again | `ingestion.clone_repo`, `vector_store.build_index` | `test_disk_full`, `test_database_full` | 1, 2 | Done |

## Embedding model

| Case | Expected behavior | User message | Code location | Test name | P | Status |
|---|---|---|---|---|---|---|
| First use | Download the model and show it as a progress stage | Downloading the embedding model (first use only). Later: Loading the embedding model | `vector_store.load_embedding_model` | `test_model_download_progress`, `test_model_download_is_shown_as_progress` | 2, 4 | Done |
| Download failure | Stop, delete the clone, keep any previous index; retry works | Could not download the embedding model. Check your connection and try again | `ingestion.load_token_counter`, `vector_store.load_embedding_model` | `test_tokenizer_download_failure`, `test_model_download_failure` | 1, 2 | Done |

## Groq

| Case | Expected behavior | User message | Code location | Test name | P | Status |
|---|---|---|---|---|---|---|
| Missing key | Error when a question is asked, before calling Groq. Indexing still works | GROQ_API_KEY is not set. Add it to backend/.env and restart | `chat.create_groq_model` | `test_missing_groq_key` | 3 | Done |
| Invalid key | No retry; key never shown | Groq rejected the API key | `chat.stream_text` | `test_invalid_groq_key`, `test_real_error_responses` | 3 | Done |
| Per-minute limit | Wait as told by `retry-after` if 60 seconds or less, at most 3 retries. A disconnect ends the wait | While waiting: This can take up to a minute. After the last retry: Groq's limit was reached. Try again shortly | `chat.stream_text`, `useChat.js` | `test_minute_limit_waits`, `test_minute_limit_gives_up_after_three_retries`, `test_retry_after_is_followed_once`, `shows the waiting message` | 3, 6 | Done |
| Daily limit | Wait is over 60 seconds, so do not retry | Groq's usage limit was reached. Try again after {time} | `chat.stream_text` | `test_daily_limit_reports_time`, `test_long_wait_makes_one_request` | 3 | Done |
| Model retired | No retry | The Groq model {model} is not available. Set GROQ_CHAT_MODEL to a current model and restart | `chat.stream_text` | `test_model_retired` | 3 | Done |
| Timeout | Up to 3 retries with increasing delays, only before any token is sent | Groq took too long to respond. Try again | `chat.stream_text` | `test_groq_timeout`, `test_real_timeout` | 3 | Done |
| No connection, or a Groq server problem | Same retry rule, then error | Could not reach Groq. Check your connection and try again | `chat.stream_text` | `test_server_error_is_retried` | 3 | Done |
| Answer reaches its length limit | Show what was written and say it was cut | This answer reached the length limit and was cut short. | `chat.stream_text` | `test_cut_short_answer_says_so` | 3 | Done |
| Empty answer | Error; not saved | Groq returned an empty answer. Try again | `chat.ChatService.answer` | `test_empty_answer_is_an_error` | 3 | Done |
| Failure mid-answer | No retry, exchange not saved, partial text stays visible | The answer was interrupted. Try again | `chat.stream_text` | `test_mid_stream_error`, `test_mid_stream_error_event` | 3, 4 | Done |

## Chat

| Case | Expected behavior | User message | Code location | Test name | P | Status |
|---|---|---|---|---|---|---|
| Empty message | 422; Send is also disabled | Enter a question | `schemas.ChatRequest`, `ChatInput.vue` | `test_empty_message`, `does not send an empty message` | 4, 6 | Done |
| Question longer than the embedding limit | Embed in pieces and average them | None | `vector_store.retrieve` | `test_long_question_is_not_cut` | 3 | Done |
| Question over the token budget | Drop oldest history, then lowest-ranked chunks; total stays under 7,000. If even one chunk does not fit, refuse | None, or: This question is too long. Shorten it and try again | `chat.fit_budget` | `test_budget_drop_order`, `test_question_stays_within_budget`, `test_question_that_cannot_fit_is_refused` | 3 | Done |
| Very long message | 422 above the limit; Send is also disabled. The text is kept, never cut | Messages can be at most 4,000 characters. This one has {count}. | `main.chat_events`, `ChatInput.vue` | `test_long_message`, `does not send a message over the limit` | 4, 6 | Done |
| Question unrelated to the repo | Model is told to say the code does not cover it. Model behavior cannot be guaranteed | Written by the model | `chat.SYSTEM_PROMPT` | `test_prompt_requires_insufficient_answer` | 3 | Done |
| No relevant code found | If nothing is retrieved, reply without calling the chat model | I could not find relevant code in this repository. | `chat.ChatService.answer` | `test_no_chunks_skips_model` | 3 | Done |
| Index replaced while a question is searching | Search the new index | None | `vector_store.retrieve` | `test_retrieve_during_a_rebuild` | 3 | Done |
| Unknown `repo_id` | 404 | This repository is not indexed. Analyze it first | `main.chat_events` | `test_unknown_repo` | 4 | Done |
| History lost after restart | Index still works; the next question starts without history | None; stated in the README | `chat.ChatMemory` | `test_restart_keeps_index_without_history` | 3 | Done |

## Browser

| Case | Expected behavior | User message | Code location | Test name | P | Status |
|---|---|---|---|---|---|---|
| Double-click | Only one request is sent | Button is disabled | `useIngest.js`, `useChat.js` | `ignores a second submit` | 5, 6 | Done |
| Refresh or disconnect during ingest | Stop after the current batch, delete the clone, release the lock, keep the finished part for next time | None. Analyzing again at once can say it is already being analyzed until the current batch ends, a few seconds later | `main.ingest_events` | `test_ingest_disconnect`, `test_interrupted_twice_keeps_all_finished_work` | 4 | Done |
| Refresh or disconnect during chat | Stop generating; do not save the exchange | None | `main.chat_events` | `test_chat_disconnect`, `test_chat_disconnect_while_waiting_for_groq` | 4 | Done |
| Server stopped during ingest | Cancel, clean up, then exit | None | `main.IngestJobs.stop_all` | `test_shutdown_stops_a_running_ingest` | 4 | Done |
| Unexpected server error | Log its type and place only | Something went wrong. Try again | `main.log_unexpected` | `test_key_never_in_errors_or_logs` | 4 | Done |
| SSE event split across chunks | Wait for the rest, including split multi-byte characters | None | `sse.js` | `parses events split across chunks` | 5 | Done |
| Server not running | Explain and offer retry | Could not reach the server. Check that it is running, then try again | `sse.js` | `explains that the server cannot be reached` | 5 | Done |
| Second server started on the same database | It stops before touching anything. The lock is released by the operating system, even after a crash | In the server window: Another copy of this server is already running. Stop it first, or use that one | `vector_store.lock_database` | `test_only_one_server_per_database`, `test_startup_cleans_up_and_keeps_index` | 8 | Done |
| Page not built yet | Explain how to build it. The API still works | The web page has not been built yet. In the frontend folder, run: npm install, then npm run build | `main.create_app` | `test_home_without_build` | 7 | Done |
| Stream ends without `done` or `error` | Treat as a failure and offer retry | Connection lost. Try again | `useIngest.js`, `useChat.js` | `reports a stream that ends early` | 5, 6 | Done |
| Question asked before indexing finishes | Message box and buttons are disabled | Analyze a repository to ask questions about it. Or: You can ask questions when the analysis finishes. | `App.vue` | `disables chat until indexing finishes` | 6 | Done |
| Retry after a failed answer | Ask the same question in the same session, replacing the failed answer. Only the last question can be retried | The error, with "Try again" | `useChat.js` | `shows an error with a retry that keeps the session` | 6 | Done |
| Failure that would only repeat, such as a missing key or a private repo | Show the message without "Try again" | The error alone | `chat.ChatError`, `ingestion.IngestionError`, `sse.js` | `test_errors_say_whether_retrying_helps`, `offers no retry when the same URL would fail again`, `offers no retry when the same question would fail again` | 8 | Done |
| Groq says how long to wait | "Try again" stays off until the wait is over | The error, with the button turned off | `chat.ChatError`, `useChat.js` | `test_wait_time_reaches_the_browser`, `turns retry on when the wait is over` | 8 | Done |
| New chat while an answer streams | Stop the answer, clear the chat, start a new session. Late text is ignored | None | `useChat.js` | `stops the running answer when a new chat starts` | 6 | Done |
| Another repo analyzed | Clear the chat and start a new session. The same repo keeps its chat | None | `useChat.js` | `clears the chat when the repo changes, but not for the same repo` | 6 | Done |
| Reader scrolls up during an answer | Stop following the text | None | `ChatThread.vue` | `follows the answer and its sources unless the reader scrolled up` | 6 | Done |
