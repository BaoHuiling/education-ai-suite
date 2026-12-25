<!-- SPDX-FileCopyrightText: (C) 2026 Intel Corporation -->
<!-- SPDX-License-Identifier: Apache-2.0 -->
# edu-agents

edu-agents adds teaching agents to Smart Classroom (SC). An agent reads a recorded class from SC, plans the work, writes a draft, checks it, and gives it to the teacher to review. Nothing is final until the teacher approves it.

The first agent writes **homework and quizzes** from a class: it lists the knowledge points the class taught, from SC's class summary, picks the ones to test and finds where in the class each was taught. It then writes the questions with answers and explanations, and checks them: a model solves each choice, true/false and fill-in question without the answer key, and judges the reference answer of each short-answer question. Questions it is unsure of are marked for the teacher.

Everything runs on the same PC as Smart Classroom and uses SC's own language model. Class recordings and transcripts do not leave the machine.

## What you need

- Windows 11 with Smart Classroom installed and set up (its text model must be downloaded). edu-agents uses SC's class sessions and SC's model.
- Python 3.11 or later.
- Node.js 20.19 or later, to build the app's pages.

On Linux, edu-agents runs in Docker next to Smart Classroom's Docker deployment: see [On Linux (Docker)](#on-linux-docker).

## Install

In a terminal, from the `edu-agents` folder:

```bash
python -m venv .venv
.venv/Scripts/pip install -r requirements.txt
.venv/Scripts/pip install --no-deps -e .
cd ui
npm install
npm run build
```

Behind a proxy, run `npm install` with `NODE_USE_ENV_PROXY=1` set, so the download of the desktop shell uses the proxy.

## Start

Start Smart Classroom first, the app or from its source folder; edu-agents does not start it. Then:

```bash
cd ui
npm run electron
```

This opens the edu-agents window and starts the edu-agents service; closing the window stops the service. If SC is not running yet, the agents are marked unavailable until SC answers.

**In a browser instead.** Start the service and open `http://127.0.0.1:8100/`:

```bash
.venv/Scripts/python -m edu_agents
```

**Try it without Smart Classroom.** This uses a sample math class and a stand-in model that gives fixed answers, so you can click through the whole flow:

```bash
.venv/Scripts/python -m edu_agents --config config/dev-mock.yaml
```

## On Linux (Docker)

On Linux, Smart Classroom runs with Docker Compose, and edu-agents runs in a container of its own next to it. You need Docker Compose v2, and Smart Classroom started from this suite's `smart-classroom/Linux` folder (its setup script or its compose files). The agents are tested only with Qwen3.5-9B as SC's text model: set `models.text_gen.vlm_name: Qwen/Qwen3.5-9B` in SC's `config.yaml` before you start SC; other models are not tested. Start SC first, then:

```bash
cd edu-agents
docker compose up -d --build
```

Open `http://<this machine>:8100/` in a browser, on this machine or another one in the network. Like SC's own page on Linux, the page has no login: keep the machine on a trusted network.

The container:

- reads SC's classes from SC's session folder, read-only: `../smart-classroom/Linux/storage/smart-classroom`. If SC keeps its storage somewhere else (SC's `STORAGE_DIR`), set `SC_SESSIONS_DIR=<that folder>/smart-classroom` before `docker compose up`;
- uses SC's model, and SC's content search for searching materials, through the port SC publishes on this machine, 8000;
- keeps its data in the Docker volume `edu-agents_edu-agents-data`.

`EDU_AGENTS_PORT` changes the port of the page (default 8100). Behind a proxy, the build uses `http_proxy` and `https_proxy` from your shell, as SC's own build does. To stop: `docker compose down`; `docker compose down -v` also deletes edu-agents' data.

## Make homework from a class

1. In the sidebar on the left, choose **New mission** on the homework agent.
2. Pick the class. Only classes whose transcription has finished in SC can be used; the others are marked "No timestamped transcript".
3. Set the number of questions (1 to 10), the question types, the difficulty, and optionally the subject and grade. Under **Your request** you can add what you want in your own words, such as "focus on the second half". Choose the language of the questions.
4. Optionally tick **Let me review the plan before questions are written**: the agent then shows you which questions it plans, from which part of the class, before it writes them.
5. Start. The mission page shows each step as it happens: what the agent read, the plan it made, the problems its checks found and what it rewrote, and how much of its time and model budget it used. If it needs something, such as the grade, it asks you on this page.
6. Review the draft. At the top are the class's knowledge points and any warnings, such as "Question 3: the AI-generated answer may be inaccurate; please check it." Each question shows the knowledge point it tests, the class time it comes from, and, when you open **Class text**, what was said there. You can:
   - approve it;
   - edit it yourself;
   - ask for changes to some questions, with your comments;
   - have it write everything again, or change direction with a comment;
   - reject it.
7. Export the approved homework as Markdown, Word (docx) or JSON.

The sidebar lists the missions; those waiting for you are marked **To review**. The window can switch between Chinese and English, and the step descriptions follow it.

## Add materials

**Materials** at the top of the sidebar opens the library:

- **Upload a class transcript** for a class that is not in Smart Classroom: a timed transcript (each line starts with `[start-end]` in seconds, like SC's `transcription_ts.txt`), optionally with its summary and topic list. The **New mission** page lists only SC's classes for now; a mission uses an uploaded class through the API, with the material's ID as its input (`"session": {"id": "<material id>"}`).
- **Add a question to the item bank**: stem, type, options, answer, difficulty and knowledge points.
- **All materials** lists the library; search it by title and text, or delete an entry.

## Known limitations

- The draft is a starting point. Answers and explanations can be wrong: the checks catch some errors, not all, and questions marked unsure still need the teacher's eye. Nothing reaches students without the teacher's approval, and edu-agents does not hand homework out or collect answers.
- The knowledge points come from SC's class summary. Without a summary the agent works from the class's topics only, and the questions are weaker. Questions are only as good as SC's transcription and topics: a badly transcribed class gives poor questions.
- It is checked with one model, Qwen3.5-9B as SC's text model. Other models may plan or write worse.
- Questions are written in Chinese or English.
- Questions added to the item bank are stored and searchable, but the homework agent does not reuse them yet.
- A class transcript uploaded on the Materials page cannot be picked on the New mission page yet (see [Add materials](#add-materials)).

## Settings

edu-agents uses the Smart Classroom on the same PC, at `http://127.0.0.1:8000`: SC's model writes the drafts and SC's classes are the material. Settings come from one file, given with `--config`; without it, `config/dev.yaml`. The common ones are in `config/`:

| File | For |
|---|---|
| `config/sc-app.yaml` | The installed Smart Classroom app starting edu-agents. Data in `%LOCALAPPDATA%\SmartClassroom\edu-agents`, removed when SC is uninstalled with its data. |
| `config/dev.yaml` (default) | Development: SC run from its source folder in this suite (`smart-classroom\Windows`), classes read straight from that folder's `storage`. Data in `edu-agents\.dev-data\data`. |
| `config/dev-mock.yaml` | Trying it without Smart Classroom. Data in `edu-agents\.dev-data\mock`. |
| `config/docker.yaml` | The Linux container of `compose.yaml`: paths inside the container (classes in `/sc-sessions`, data in `/data`). |

To change something, copy one of them and start with `--config` pointing at your copy. Relative paths in a file start at the `edu-agents` folder.

The window starts the service with the default settings. To use other settings in the window, start the service yourself first (`.venv/Scripts/python -m edu_agents --config ...`); the window then uses it. `EDU_AGENTS_URL` in the environment of `npm run electron` points the window at a service at another address.

**Smart Classroom on another machine.** Put its address in your settings file:

```yaml
sc_url: http://10.0.0.5:8000
```

Reading classes needs a Smart Classroom newer than 2026.3.0, which serves timestamped transcripts; with 2026.3.0 every class is marked "No timestamped transcript".

**Searching materials.** edu-agents keeps a keyword index of the text of every class and file it holds. For search by meaning as well, it uses Smart Classroom's content search, the service SC starts when its content search feature is on:

```yaml
content_search_url: http://127.0.0.1:9011
```

`config/sc-app.yaml` and `config/dev.yaml` have this line; `config/docker.yaml` uses SC's app, which passes the requests on. Without the line, or while SC's content search is not running, search is by keyword only and catches up by itself when the service comes back. `GET /api/v1/health` shows the state under `retrieval`.

## Your data

edu-agents copies each class it uses from Smart Classroom into its data folder, together with the drafts, every version the teacher saw or edited, and the exports. The folder holds:

- `db/`: the missions, drafts and their history, and the keyword search index;
- `blobs/`: the copied class files;
- `exports/`: exported files;
- `profile.yaml`: regional settings, such as which agents are enabled.

The step log on the mission page shows IDs, counts and reasons, never words from the class or text the model wrote.

With content search configured, the text of each uploaded file and approved draft is also stored in SC's content search, on the same machine, under its own name (`edu-agents`). Classes are not, because Smart Classroom indexes its classes itself. Deleting a material in edu-agents deletes it there too. Only the latest version of a material is kept there. If you delete the data folder, the next start removes what the old one left in content search (with a Smart Classroom newer than 2026.3.0, which can delete by metadata; with 2026.3.0 the old entries stay, and edu-agents ignores them).

## When something goes wrong

| What you see | What to do |
|---|---|
| The agent is unavailable: "Smart Classroom is not reachable" | SC is not running or still loading. Start the Smart Classroom app and wait a minute or two; the agent becomes available by itself. If it stays unavailable, check in the SC app that its service runs. |
| A class is marked "No timestamped transcript" | Its transcription has not finished in SC, or SC did not save timestamps for it: process the class in SC first. Smart Classroom 2026.3.0 does not serve timestamped transcripts at all; update SC. |
| The window says Python was not found | Run the install steps. |
| `npm install` fails to download Electron | Set `NODE_USE_ENV_PROXY=1` when you are behind a proxy. |

Log: `%APPDATA%\edu-agents\backend.log` for the service started by the window.

## API

The service's API is at `http://127.0.0.1:8100/api/v1`; it is described in [docs/openapi.json](docs/openapi.json). To start a homework mission and follow its events:

```bash
curl -X POST http://127.0.0.1:8100/api/v1/missions -H "Content-Type: application/json" \
  -d '{"agent": "homework", "inputs": {"session": {"sc_session_id": "<SC session id>"}}, "params": {"question_count": 4, "grade": 7}}'
curl -N http://127.0.0.1:8100/api/v1/missions/<mission id>/events
```

When the draft is ready, the mission waits for review. Answer with `POST /api/v1/missions/<mission id>/resume` and one of the actions `approve` (with `artifact_version`), `edit`, `revise`, `regenerate`, `redirect` or `reject`.

To add a material, such as a question for the item bank or a class transcript from elsewhere, upload it. Each file goes in a part named after its file role (`GET /api/v1/types` lists the types, their fields and file roles). The upload returns an import ID at once; `GET /api/v1/imports/<import id>` shows when it is stored and indexed. The same upload again (same type, fields and file contents, whatever the file names) adds nothing: its import ends with the material the first one made.

```bash
curl -F type=core.item -F 'fields={"stem": "Why do leaves look green?", "type": "short_answer", "answer": "Chlorophyll reflects green light.", "status": "approved"}' \
  http://127.0.0.1:8100/api/v1/materials
curl -F type=sc.session -F 'fields={"sc_session_id": "biology-0312"}' -F transcript_ts=@transcription_ts.txt \
  http://127.0.0.1:8100/api/v1/materials
curl "http://127.0.0.1:8100/api/v1/materials?q=leaves"
```

A program on the same machine can instead send JSON with file paths, `{"type": "...", "files": {"<role>": "C:\\...\\file.txt"}}`, and the service reads the files itself; this is refused from other machines and when an auth token is set.

## More

- [Writing an agent pack](docs/adding-a-agent-pack.md): add an agent of your own.
- [Adding a tool](docs/adding-a-tool.md): give agents a new way to read materials.
- [Developing edu-agents](docs/development.md): source layout, tests, the development server.
