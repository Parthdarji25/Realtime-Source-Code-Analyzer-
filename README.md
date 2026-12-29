# Source Code Analyzer

Paste a public GitHub URL, wait while its Python code is indexed, then ask questions about it. Answers stream in as they are written, and each one lists the files and lines it was based on.

Indexing runs on your computer. **Your questions, recent chat and the matching code are sent to [Groq](https://groq.com),** which runs the chat model. Do not analyze a repository whose code you do not want to send there.

This app is for one person on their own computer. It has no login, so do not expose it to a network.

## Setup

You need Git, Python 3.12, Node.js 22.13 or later (or 24), about 1.5 GB of disk space, and a free [Groq API key](https://console.groq.com/keys). It was built and tested on Windows 10 with Python 3.12.4 and Node 22.14.0.

Run these from the project folder.

**Windows (PowerShell)**

```powershell
python -m venv .venv
.venv\Scripts\python -m pip install --upgrade pip
.venv\Scripts\python -m pip install -r backend\requirements.txt
Copy-Item backend\.env.example backend\.env
cd frontend
npm ci
npm run build
cd ..
```

**Linux or macOS (not tested)**

```bash
python3 -m venv .venv
.venv/bin/python -m pip install --upgrade pip
# Linux only: the CPU build, which avoids a very large GPU download
.venv/bin/python -m pip install torch==2.16.0 --index-url https://download.pytorch.org/whl/cpu
.venv/bin/python -m pip install -r backend/requirements.txt
cp backend/.env.example backend/.env
(cd frontend && npm ci && npm run build)
```

Then open `backend/.env` and put your key after `GROQ_API_KEY=`. **Put it in `.env`, never in `.env.example`:** Git ignores the first file but commits the second.

On Windows, keep `.venv` in the project folder. Inside `backend`, some file paths become too long.

## Run

```powershell
cd backend
..\.venv\Scripts\python -m uvicorn app.main:app --host 127.0.0.1 --port 8000
```

Open http://127.0.0.1:8000. On Linux or macOS, use `../.venv/bin/python`. Press Ctrl+C to stop.

The first analysis also downloads the embedding model (about 133 MB). After each start, loading that model can take 15 to 70 seconds.

### Development

Run the server as above. In a second window:

```powershell
cd frontend
npm run dev
```

Open http://127.0.0.1:5173. Changes to the page appear at once, and Vite passes requests to the server on port 8000. After changing the page, run `npm run build` to update the version on port 8000.

## Settings

All settings go in `backend/.env`. Restart the server after a change.

| Name | Default | Meaning |
|---|---|---|
| `GROQ_API_KEY` | none | Needed for chat, not for indexing |
| `GROQ_CHAT_MODEL` | `openai/gpt-oss-120b` | Chat model, run by Groq |
| `EMBEDDING_MODEL` | `BAAI/bge-small-en-v1.5` | Local model used for search. After a change, each repository must be analyzed again |
| `MAX_PYTHON_FILES` | 2000 | Largest number of Python files |
| `MAX_FILE_BYTES` | 1000000 | Larger files are skipped |
| `MAX_CHUNKS` | 5000 | Largest number of code pieces |
| `CLONE_TIMEOUT_SECONDS` | 120 | Time allowed for the download |
| `RETRIEVAL_K` | 8 | Pieces of code given to the model for each question |
| `MAX_MESSAGE_CHARS` | 4000 | Server limit. The page itself always stops at 4,000 |
| `MAX_HISTORY_EXCHANGES` | 4 | Past questions remembered |
| `MAX_QUESTION_TOKENS` | 7000 | Total Groq tokens allowed for one question |

[backend/.env.example](backend/.env.example) lists the rest.

## Tests

No key or network is needed.

```powershell
cd backend
..\.venv\Scripts\python -m pytest
cd ..\frontend
npm test
```

The backend tests take about 2 to 5 minutes. If Vitest says it "failed to find the runner", your terminal's path starts with a lowercase `c:`. Run `cd` to the folder with `C:` and try again.

## Good to know

- **Refreshing the page clears the chat.** It also stops a running analysis, but the finished part is kept: analyze the repository again to continue.
- **Analyzing the same repository again reuses its index.** If the code has changed, only new or changed parts are indexed.
- **Indexes survive a restart; chat history does not.**
- **Only one server can run at a time.** A second one stops with "Another copy of this server is already running".
- To delete all indexes, stop the server and delete `backend/db`.

## Known limits

- **Only public GitHub repositories, and only `.py` files** saved as UTF-8, on the default branch.
- **Indexing is slow without a graphics card:** about 2 to 5 pieces of code per second on a 2-core laptop. A repository at the 5,000-piece limit takes about 25 to 40 minutes.
- **Groq's free limits are small.** On 2026-12-29 they were 8,000 tokens a minute, 200,000 tokens a day, 10 requests a minute and 100 requests a day. A question used about 3,000 tokens in our live test and can use up to 7,000. A follow-up makes two requests. The app waits when it reaches the minute limit.
- **Answers can be wrong.** The model sees only the 8 best matches, so questions about the whole project may get partial answers. Check the listed lines.
- **Sources list all the code given to the model,** including parts it did not use.
- **Follow-ups that refer to the wording of the last answer,** such as "shorten that", may fail when the matching code is large.
- **Code in a repository can try to mislead the model.** The app reduces this risk but cannot remove it.
- **Secrets inside an analyzed repository are not detected** and can be sent to Groq.
- **Two dependencies have published flaws with no fix yet.** See [Security](docs/SECURITY.md#known-vulnerable-dependencies).

## More

- [Architecture](docs/ARCHITECTURE.md): how the parts connect, and why
- [Edge cases](docs/EDGE_CASES.md): what happens when things go wrong, and which test proves it
- [Security](docs/SECURITY.md): threats, protections and what remains
