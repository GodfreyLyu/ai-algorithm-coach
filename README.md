<!-- File purpose: Explain local setup, daily training, scheduling, and project scope. -->

# ai-algorithm-coach

A local algorithm coach with a durable training record.
The Skill handles the conversation. Python handles the rules. SQLite stores the facts.

The local Skill loop needs no database server, model API key, or web service.
The optional local panel uses React with TypeScript and FastAPI. It displays saved
plans, records feedback in the same database, and shows topic completion rates.
An optional stdio MCP server gives chat hosts access to plans, history, and feedback.

[Quick start](#quick-start) · [Training prompts](#customize-training-with-prompts) ·
[Daily scheduling](#schedule-daily-training) ·
[Local Web panel](#run-the-local-web-panel) ·
[MCP server](#run-the-mcp-server-preview) · [Commands](#commands)

## What works

- Create a daily plan from saved records.
- Continue unfinished practice first by default, or preview a custom daily mix.
- Record A–F results, time, and optional details.
- Keep feedback history and accept explicit corrections.
- Retry a submission without counting it twice.
- Derive weak areas and due reviews from recorded evidence.
- Back up the database and check its integrity.
- Package the core with the Skill for use outside this repository.
- Restrict training with dated, versioned scope policies.
- Preview a policy before a host-approved activation.
- Import additional problem metadata without replacing existing entries.
- Save version-bound code and host-model complexity reviews without a model API.
- Read problem history and confirmed learning checkpoints from current records.
- View existing daily plans and save feedback through the optional local Web panel.
- Read independent completion rates by topic and language, with sample counts.

The `standard` profile defaults to five Java problems per day. Unfinished work
can fill every slot. You can change the language, daily target, problem mix,
timezone, preferred run time, and review rules.
Scope policies constrain eligibility. They do not replace the learning rules.

Use `init --profile tokyo-interview-v1` for the optional
[interview profile](skills/algorithm-coach/references/interview-profile.md).
It requires research for new problems. Without a custom mix, it targets up to
four base items and one supplement, subject to `daily_count`. A sixth slot
requires a target of at least six and either unfinished work or a recorded
justification.

## Requirements

- Python 3.12 or later, with `sqlite3` and timezone data.
- A private directory on local disk for a schema version 4 database.
- For the local Skill, a host that can run commands and read and write that directory.

The terminal commands also work without an agent. With a text-only or remote
client that cannot reach your local workspace, use the CLI or local Web panel for
saved records.

## Quick start

### Set up the workspace

Run the examples from the repository root. Set a private absolute data path
outside the checkout. If you already have a workspace, use the directory that
contains its `coach.sqlite3` and skip `init`. For a new workspace, replace `UTC`
with your training timezone. `plan` saves or reads the first assignment.

```sh
export ALGORITHM_COACH_DATA_DIR="/path/to/private/coach-data"
python3.12 skills/algorithm-coach/scripts/coach.py init --timezone UTC --daily-count 5 --language Java
python3.12 skills/algorithm-coach/scripts/coach.py plan
```

If a command returns `not_initialized`, check the path for your existing store.
Initialize a new workspace only when you intend to create one. On
`schema_mismatch`, use a compatible store. Schema conversion is external maintenance.

The export applies to the current shell and its child processes. For a desktop
agent or scheduled task, set it in that session's tool environment or provide the
absolute data path in the private prompt. Place `--data-dir PATH` before the
subcommand to select the store for one invocation.

### Load the Skill in your agent

Build the full Skill into a new directory for your host. The bundle includes
`SKILL.md`, supporting files, and the Python source. It uses your installed Python.

```sh
# Codex
python3.12 scripts/packaging/build_skill.py --output "$PWD/.agents/skills/algorithm-coach"

# Claude Code
python3.12 scripts/packaging/build_skill.py --output "$PWD/.claude/skills/algorithm-coach"
```

Open a local session in this checkout so the agent can use the project Skill.
If the Skill is missing from the menu, refresh it with a new local session.

- **Codex.** Select `algorithm-coach` in the desktop composer or type
  `$algorithm-coach` in the CLI. [Codex Skill setup](https://learn.chatgpt.com/docs/build-skills#where-codex-loads-local-skills)
- **Claude Code.** Type `/algorithm-coach` in the local session.
  [Claude Code Skill setup](https://code.claude.com/docs/en/skills#choose-where-skills-load)
- **Ollama with a local model.** Use the Claude Code bundle above. In the same
  checkout, run `ollama launch claude` and select a local model that supports tool
  calling. Invoke `/algorithm-coach` in the resulting session. Ollama serves the
  model. Claude Code loads the Skill and runs its tools.
  [Ollama and Claude Code](https://docs.ollama.com/integrations/claude-code)
- **Other agents.** Import the complete bundle using your host's Skill loader.
  With local shell access and no Skill loader, ask the agent to read the Skill
  instructions and use the entry script. With plain `ollama run` or a text-only
  client, run the CLI commands locally. [Standalone bundle](#installable-skill-bundle) and
  [Skill instructions](skills/algorithm-coach/SKILL.md)

### Create a daily problem set

After selecting the Skill, you can paste a request like this. Supply the data
path if the host has no configured `ALGORITHM_COACH_DATA_DIR`.

```text
Use the algorithm-coach Skill and my existing workspace at /path/to/private/coach-data.
Use plan to save or load today's problem set in the workspace timezone.
List the problems with their official links.
```

For a browser session, ask it to start today's training and return the local
feedback link. The Skill uses `start-session` for this request. [Web setup](#run-the-local-web-panel)

From the terminal, use `plan` to create or reuse the assignment. Use `show` to
read an existing assignment. Both commands accept `--date YYYY-MM-DD`.

```mermaid
flowchart TD
    accTitle: Choose a daily training command
    accDescr: Use show to read a saved plan, plan to save or reuse a plan, or start-session to prepare the plan and panel. Check the reason if planning is blocked. With a saved plan, use the panel when ready or give feedback in chat or the CLI.
    task(["What do you need?"])
    task -->|Read a saved plan| read["show"]
    task -->|Plan and Web panel| session["start-session"]
    task -->|Prepare a plan| plan["plan"]
    session -->|Web ready with a plan| browser["Open the returned URL"]
    session -->|Web unavailable with a plan| fallback["Use the saved plan<br/>in chat or the CLI"]
    session -->|Plan blocked| reason["Check the planning reason"]
    plan -->|Plan saved| fallback
    plan -->|Plan blocked| reason
    classDef default fill:transparent,stroke:#8a9bb0
    classDef accent fill:#e8f1ff,stroke:#3d67aa,color:#102240,stroke-width:2px
    class session,browser accent
```

```sh
python3.12 skills/algorithm-coach/scripts/coach.py plan
python3.12 skills/algorithm-coach/scripts/coach.py show
```

The planner uses saved practice, due reviews, and the active scope to select from
the catalog. Running `plan` again for the same date returns the published plan.
The next training date can continue the same unfinished attempt.

A partial plan reports its shortfall in `data.diagnostics`. If no item can be
scheduled, `plan` returns `data.status: "blocked"` and `data.diagnostics.reason`.
It saves no plan. In that case, `show` returns `not_found`.
See [training scope](#set-a-training-scope) and [problem metadata](#add-problem-metadata).

### Customize training with prompts

Select the Skill in your agent and paste a prompt below. You can edit the
numbers, topics, or problem IDs. Use the existing workspace set up above.

#### Change the daily target and language

```text
Use the algorithm-coach Skill. Set my daily plan target to four problems and
my practice language to Python. Read config first and use its current revision
for the update. Read back the saved target and language.
```

The target includes unfinished work and reviews. New settings apply when a
plan is first saved. The active scope and training profile can limit the result.

#### Preview a daily problem mix

```text
Use the algorithm-coach Skill. Preview three slots for tomorrow in my workspace
timezone. Choose two due retests for recorded weaknesses and one new problem.
Show any missing slots and unfinished work left pending. Wait for my approval
before saving the settings. Keep my scheduled time unchanged.
```

The CLI can preview the same mix without saving settings or allocating attempts.
It defaults to today. Add `--date YYYY-MM-DD` to preview another training date.

```sh
python3.12 skills/algorithm-coach/scripts/coach.py config --preview \
  --changes '{"daily_count":3,"daily_mix":{"slots":[{"category":"weak","count":2},{"category":"new","count":1}]}}'
```

The planner fills slots in order. Counts must sum to `daily_count`. A `weak`
slot takes a due retest with recorded weakness. A `review` slot takes other due
retests. A `new` slot requires a problem with no recorded practice in any language.

By default, unfinished attempts use only `continue` slots. This example leaves
them pending. Set `daily_mix.continuation` to `fill_unused` to let them fill
unused slots. The preview still reports gaps in `data.daily_mix.category_shortfalls`.
See `data.daily_mix.unallocated_backlog` for work left pending.

To save the mix, replace `--preview` with `--expected-revision` and the value
of `data.current_revision`. Omit `--date`. Published plans keep their items.
Set `daily_mix` to `null` to restore the profile's selection rules. This leaves
`daily_count` unchanged unless you update it too.
See [daily mix and run time](skills/algorithm-coach/references/settings.md).

#### Choose topics, difficulty, and a daily cap

```text
Use the algorithm-coach Skill. Propose a scope for seven training dates starting
tomorrow in my workspace timezone. Allow Easy problems tagged array or
hash-table. Set a hard cap of three distinct allocations per day across plans
and manual practice. Preview the proposal. Show the scope, hash, dates,
selected candidates, paused work, shortfall, and expiry fallback. Show any
activation blockers. Wait for my approval to activate it.
```

#### Use a hand-picked set of eligible problems

```text
Use the algorithm-coach Skill. For the next training date with no published
plan, propose a one-day scope allowing only leetcode:1, leetcode:20, and
leetcode:704. Preview which problems the planner would select. Show the scope
and hash, plus any inherited limits, paused work, shortfall, or activation
blockers. Wait for my approval to activate it.
```

The ID list defines the eligible pool. The planner uses the saved practice
history and the plan target to select from it. After approving the exact scope
proposal and activating it, ask for a plan inside that date window.
[Policy approval steps](docs/policies.md#proposal-preview-approval-activation)

#### Search online and import new problems

```text
Use the algorithm-coach Skill. Search online for and import up to four new
Medium LeetCode graph problems that use breadth-first search. Use my existing
workspace. Read my catalog, capabilities, and effective training scope first.
Choose problems that are absent from my catalog and fit that scope.

Use your host's web tools to open each official problem page. Check the
problem number, title, difficulty, and canonical link. Map topics to existing
catalog tags. Prepare a batch with only id, title, difficulty, tags, and url.

Preview the exact batch with catalog preview. If import_allowed is true, use
catalog import with the preview payload_hash as --expected-hash and a stable
submission ID. Check the applied receipt and read back the imported entries.
List the added problems with official links. Report any blockers or shortfall.
```

Edit the count, difficulty, and topic to fit your needs. Imported problems enter
the candidate pool for future plans. A host without web access can preview a
metadata file you supply. [Catalog discovery workflow](docs/catalog-discovery.md#use-through-a-host-agent)

### Save feedback

The plan returns stable attempt IDs. Your Skill host uses those IDs internally.
You can then say, for example, "The first problem is D. I spent 20 minutes."
The Skill records the result through the tool and checks its receipt.
You do not need to paste plan data into the conversation each day.

For direct CLI use, take `attempt_id` and `attempt.revision` from the same item
in `show`. Pass the revision as `--expected-revision`. The example assumes a
first report at revision 0. A continued attempt may already have feedback.
Report cumulative minutes for the whole attempt.
Choose one submission ID for this action. Reuse it only when retrying that action.

```sh
python3.12 skills/algorithm-coach/scripts/coach.py feedback \
  --attempt ATTEMPT_ID_FROM_PLAN \
  --submission example-first-feedback \
  --expected-revision 0 \
  --changes '{"result":"D","elapsed_minutes":20}'
python3.12 skills/algorithm-coach/scripts/coach.py state
```

## Schedule daily training

Your agent or system scheduler starts each run. The optional `run_time` setting
records the desired local time. The workspace timezone determines the training
date. Read `config` first and use its `data.revision` for the update. The example
uses revision 1 from the quick start and sets the time to 08:00.

```sh
python3.12 skills/algorithm-coach/scripts/coach.py config
python3.12 skills/algorithm-coach/scripts/coach.py config \
  --changes '{"run_time":"08:00"}' --expected-revision 1
python3.12 skills/algorithm-coach/scripts/coach.py schedule show
```

`schedule show` returns the workspace ID, daily rule, cron expression, next runs,
and any timing warnings. If no time is saved, it reports `configured: false`.
For a new task, choose one scheduler below. To change an existing task, edit it
in place. Keep times and problem counts out of the task prompt.

After setup, pass the rule and timezone shown by your scheduler to `schedule check`.
Use either the daily rule or the five cron fields. These examples assume UTC.

```sh
python3.12 skills/algorithm-coach/scripts/coach.py schedule check \
  --observed-rrule "FREQ=DAILY;BYHOUR=8;BYMINUTE=0" --observed-timezone UTC
python3.12 skills/algorithm-coach/scripts/coach.py schedule check \
  --observed-cron "0 8 * * *" --observed-timezone UTC
```

Check `data.match` and `data.differences`. The command compares the supplied
values with the saved settings. It cannot read or edit the scheduler itself.

### Run the Skill on a schedule

Use a local agent task when the run should include the Skill workflow, such as
processing pending code reviews. Set up the Skill and Web panel once. Use the
same checkout and private data path for manual and scheduled runs.

- **Codex desktop.** In **Scheduled**, create a daily task for this local project.
  Choose the local checkout as the execution environment. Mention
  `$algorithm-coach` in the task prompt. [Codex scheduled tasks](https://learn.chatgpt.com/docs/automations?surface=app)
- **Claude Code Desktop.** In **Code** → **Scheduled**, create a local task for
  this folder. Select **Daily** and set the time. [Claude Code scheduled tasks](https://code.claude.com/docs/en/desktop-scheduled-tasks)

For example, set 08:00 in the scheduler and use these instructions for each run.

```text
Use the algorithm-coach Skill with the existing workspace at /path/to/private/coach-data.
Follow the daily workflow and use start-session for today's training in the workspace timezone.
Return the saved problem set and the exact feedback URL when Web status is ready.
If the panel is unavailable, return the saved plan and the reported reason.
```

Test the prompt once in a local session. Verify that the task can run Python,
read and write the chosen workspace, and start and reach the loopback server.
Keep the computer awake and the desktop app open for local desktop tasks.

### Schedule the CLI directly

Use this path for a scheduled plan with any agent or no agent. On a machine with
`cron` enabled, add these lines with `crontab -e`. Replace the paths with absolute
paths to your interpreter, checkout, and existing workspace.

```cron
COACH_PYTHON="/path/to/bin/python3.12"
COACH_ENTRY="/path/to/ai-algorithm-coach/skills/algorithm-coach/scripts/coach.py"
ALGORITHM_COACH_DATA_DIR="/path/to/private/coach-data"
0 8 * * * "$COACH_PYTHON" "$COACH_ENTRY" plan > "$ALGORITHM_COACH_DATA_DIR/last-scheduled-run.log" 2>&1
```

This triggers at 08:00 in the scheduler's timezone. To prepare the plan and start
the panel on that schedule, complete the Web setup below, set `COACH_PYTHON` to
the absolute path to `.venv/bin/python`, and change `plan` to `start-session`.
Read the session URL and status from `last-scheduled-run.log`.

## Run the local Web panel

### Prepare the Web environment

Use Python 3.12 or later and Node.js 24. Run this setup from the repository root.
Reuse the MCP environment if you already have one. Use a browser on the same
computer as the service. Managed startup is available on macOS and Linux.

```sh
python3.12 -m venv .venv  # Skip this line if .venv exists.
.venv/bin/python -m pip install -r requirements-web.txt
npm ci --prefix web
npm run build --prefix web
```

To launch from an installed Skill, create `web.toml` in the private data directory
and use absolute paths to the Web interpreter and built UI in this checkout.

```toml
# File purpose: Point an installed Skill to the local Web environment and assets.
[web]
python = "/path/to/ai-algorithm-coach/.venv/bin/python"
static_dir = "/path/to/ai-algorithm-coach/web/dist"
```

For a portable Skill with its own UI assets, see [standalone Web bundles](docs/web.md#standalone-web-bundle).

### Start, check, or stop a session

In chat, ask the Skill to start today's training and include the feedback link.
To start from the checkout, use the same private data directory as the Skill.

```sh
.venv/bin/python skills/algorithm-coach/scripts/coach.py start-session
```

`start-session` returns `data.plan` and `data.web` separately. Check the plan
even when the service is ready. If `data.plan.status` is `blocked`, the panel
has no assignment for that date. Check `data.plan.diagnostics.reason`.
Open the exact `data.web.url` when `data.web.status` is `ready`. The URL binds the
date and workspace identity. It contains the actual port. If Web startup fails,
you can still give feedback on a saved plan in chat or the CLI.

Inspect or stop the managed Web service with these commands.

```sh
python3.12 skills/algorithm-coach/scripts/coach.py web status
python3.12 skills/algorithm-coach/scripts/coach.py web stop
```

To open the panel for existing plans, use the service URL from `web status` if
it is ready. To serve the panel without preparing a plan, run the foreground
server below. Open the URL shown in the terminal. Stop the server with Ctrl+C.

```sh
.venv/bin/python scripts/serve_web.py --data-dir "$ALGORITHM_COACH_DATA_DIR"
```

### Use the Web panel

The Web panel and Skill use the same SQLite records. The panel reads saved plans.
Create a missing plan with the Skill or CLI, then click **Refresh** in the panel.

| Feature | What it does |
| --- | --- |
| Training record | Browse saved plans by date. Open official problem links and see which attempts have a recorded result. |
| Feedback | Save A–F, cumulative minutes, and optional details such as complexity and where you got stuck. The panel can open the next unanswered problem after saving. |
| Corrections and retries | Use **Correct saved record** to fix a prior entry while preserving its history. A committed receipt confirms a save. **Retry save** reuses the same submission to avoid duplicate writes. |
| Solution editor | Save code and input sizes for a specific feedback revision. See whether the review is pending, reviewed, or stale. The Skill host can analyze pending code in a later session. |
| Practice activity | View daily result counts over four or twelve weeks, with a chart and table. |
| Topic scores | See independent completion rates, sample sizes, and stable-mastery counts by language and topic. Select a topic to inspect its saved problem results. |

Scores use each problem's latest valid A–D result in the selected language.
Each topic's rate is the share of those problems with a self-reported A for
independent AC. See the [Web guide and screenshots](docs/web.md#interface-design)
and [feedback meanings](#feedback-meanings).

## Run the MCP server (preview)

The optional stdio MCP server exposes three tools over the shared Coach:
`get_or_create_daily_plan`, `get_problem_history`, and `record_feedback`.
It needs the `mcp` extra. The base install and the Skill stay dependency-free.

Use the same `.venv` as the Web panel. Set `ALGORITHM_COACH_DATA_DIR` to the
absolute path of the initialized workspace from the [quick start](#set-up-the-workspace).
The MCP server requires that path as a startup argument.

```sh
python3.12 -m venv .venv  # Skip this line if .venv exists.
.venv/bin/python -m pip install -e '.[mcp]'
.venv/bin/python -m algorithm_coach.mcp_server --data-dir "$ALGORITHM_COACH_DATA_DIR"
```

- The server never creates a store. An uninitialized directory fails at startup
  and stays unchanged.
- The data directory is bound at startup. Tools do not accept paths.
- stdout carries only the MCP protocol. Logs and startup errors go to stderr.
- The server saves the `workspace_id` at startup. Every call checks it on the
  same connection before it reads or writes. If the database was replaced
  by another workspace, the call returns `workspace_mismatch` and changes nothing.
  Confirm the data directory, then restart the server.
- Every tool schema forbids unknown fields.

### `get_or_create_daily_plan`

- Arguments: `training_date` (`YYYY-MM-DD`, optional) and `create_if_missing`
  (JSON boolean, default `false`).
- By default the tool only reads. It returns `ready` or `missing`.
  Pass `create_if_missing: true` to publish a missing plan. A date that cannot
  be planned returns `blocked` with the Coach reason.
- An omitted `training_date` uses today in the workspace timezone.
- Each `ready` item carries `attempt_id`, the current `revision`, and a short
  feedback summary. Feedback never changes plan membership.

### `get_problem_history`

- Argument: `problem_id`, such as `leetcode:1`. It only reads.
- Returns `problem_id`, `title`, and `attempts`. Each attempt has `attempt_id`,
  `planned_date`, `practice_date`, `language`, the current `revision`, a feedback
  summary, and every saved revision.
- Each revision keeps `revision`, `submission_id`, `kind`, `changes`, the full
  `snapshot`, and its timestamps. A client that lost a receipt can find its write
  by `submission_id`.

### `record_feedback`

- Arguments: `attempt_id`, `submission_id`, `expected_revision`, `changes`, and
  `kind` (`progress` by default, or `correction`).
- `changes` accepts only `result`, `elapsed_minutes`, and `blocked_on`.
  An omitted field keeps its saved value. An explicit `null` asks to clear it.
- Use `kind: "correction"` to clear or reduce cumulative minutes, undo a
  completed result (`A`, `B`, or `C`), or reduce reported assistance (such as
  changing `B` to `A`). These changes return `validation_error` under `progress`
  and save no revision.
- `expected_revision` must equal the current attempt revision.
- Choose a new `submission_id` for each new report. Retry with the same ID and the
  same arguments to get the original receipt without a second write.
- The receipt has `submission_id`, `attempt_id`, `revision`, `status`, `saved_at`,
  and `state_version`. Results and minutes remain self-reports.

### Results and errors

The tools report failures in two layers:

| Case | Example | Client sees |
| --- | --- | --- |
| Request breaks the argument schema | `create_if_missing: "true"`, `elapsed_minutes: "28"`, or an unknown field such as `data_dir` | An MCP tool error: `is_error = true`. Coach is not called. |
| Coach rejects a schema-valid request | See the codes below | `{"ok": false, "error": {"code", "message", "details"}}` |
| Normal result | A plan, a history, or a receipt | `{"ok": true, "data": {...}}` |

Business error codes stay distinct:

- `validation_error`: a value Coach rejects, such as `training_date: "2026-02-30"`,
  negative minutes, or empty `changes`.
- `not_found`: an unknown attempt or problem.
- `revision_conflict`: a new write with a stale `expected_revision`. `details`
  holds the current revision and feedback. Reload, then retry with a new ID.
- `idempotency_conflict`: a reused `submission_id` with different content.
- `workspace_mismatch` and `not_initialized`: the bound store changed or is missing.

A missing or blocked plan is `data.status`, not an error.

### Chat host example (preview)

`examples/coach_mcp/chat.py` is a terminal chat host built on Pydantic AI.
It starts the stdio server with the current Python and loads the
[MCP Skill](skills/algorithm-coach-mcp/SKILL.md) as its instructions.
It needs the `mcp-demo` extra and a model name from `--model` or `ALGORITHM_COACH_MODEL`.
The extra includes the Anthropic provider, so `anthropic:<model-id>` works as is.
That provider reads its key from the `ANTHROPIC_API_KEY` environment variable.
Other Pydantic AI providers need their own `pydantic-ai-slim` extra.
`--model anthropic:<model-id>` overrides `ALGORITHM_COACH_MODEL`.
The steps below run it against a new synthetic workspace.

- Model credentials stay in the host. The server child gets only `PYTHONPATH`
  and the MCP SDK's safe base environment.
- The chat host keeps conversation history in memory. It sends prompts and tool
  results to the selected model provider. Use synthetic records for the demo.
- The host hides the `submission_id` argument from the model. It creates the ID
  before sending and reuses it for the same write in one turn.
- If a receipt is lost or `record_feedback` returns `storage_error`, the host
  checks history by that ID. Without a match it reports the result as unconfirmed.
  It does not resend.
- Feedback calls run one at a time, even when one model response holds several.
- After `revision_conflict`, the host re-reads the record and blocks more writes
  to that attempt in the same turn. It never raises `expected_revision` itself.
- The host rejects a non-integer `expected_revision`, such as `0.0`, before it
  creates an ID or sends anything. The model can fix it in the same turn.

#### Run the synthetic demo

The demo shows one unfinished attempt that continues into today and gets new
feedback. Every command uses the same `DEMO_DIR`. It is a new temporary
directory, so the demo never touches an existing training database.
Run the commands from the repository root in one shell.

```sh
DEMO_ROOT="$(mktemp -d)"
DEMO_DIR="$DEMO_ROOT/workspace"
python3.12 -m venv "$DEMO_ROOT/venv"
"$DEMO_ROOT/venv/bin/python" -m pip install -e '.[mcp-demo]'
"$DEMO_ROOT/venv/bin/python" examples/coach_mcp/seed_demo.py --data-dir "$DEMO_DIR"
```

`seed_demo.py` uses the Coach API only. It initializes the workspace with
`Asia/Tokyo` and one daily item. It publishes yesterday's plan in that timezone
and saves a synthetic `D` with 12 minutes for its attempt. Its JSON output shows
`today.training_date` with `plan_status: "missing"`, and yesterday's
`training_date`, `problem_id`, `attempt_id`, `submission_id`, and `revision` (1).
Today's plan stays missing, so the chat host must create it.
The seed refuses a directory that already has `coach.sqlite3`, or one inside
this repository. It exits with code 2 and changes nothing.
Finish the demo on the same local day in Tokyo. Otherwise yesterday shifts.

Start the chat host with an Anthropic model. Set the key in your own shell only.

```sh
export ANTHROPIC_API_KEY='<your-api-key>'
export ALGORITHM_COACH_MODEL='anthropic:<model-id>'
"$DEMO_ROOT/venv/bin/python" examples/coach_mcp/chat.py --data-dir "$DEMO_DIR"
```

Type these turns at the `you>` prompt:

1. `I only have 30 minutes today. Let's start with the problem I didn't finish yesterday.`
   The host trace should show a plan read that returns `missing`, then one
   call with `create_if_missing: true` that returns `created=True`. Today's
   plan item must have the seed's `attempt_id` and `revision=1`.
   Copy its `problem_id` from the trace.
2. `Record a C for that problem. I spent 28 minutes on it in total.`
   The trace should show `record_feedback [applied]` with the same
   `attempt_id`, `revision=2`, and a new `submission_id`. Note both values.
3. `exit`
   The host closes its MCP server.

Then read the history through a new MCP server process. No model is involved.

```sh
PROBLEM_ID='<problem_id from the chat trace>'
"$DEMO_ROOT/venv/bin/python" examples/coach_mcp/read_history.py --data-dir "$DEMO_DIR" --problem-id "$PROBLEM_ID"
```

Check the output against the chat trace:

- It has one attempt with the seed's `attempt_id` and current `revision` 2.
- Revision 1 is the seed's `D` with 12 minutes and the seed `submission_id`.
- Revision 2 is `C` with `elapsed_minutes` 28. Its `submission_id` and
  `revision` match the chat receipt. That `submission_id` appears only once.

`read_history.py` needs only the `mcp` extra. It runs without model credentials:

```sh
python3.12 -m venv "$DEMO_ROOT/venv-mcp"
"$DEMO_ROOT/venv-mcp/bin/python" -m pip install -e '.[mcp]'
"$DEMO_ROOT/venv-mcp/bin/python" examples/coach_mcp/read_history.py --data-dir "$DEMO_DIR" --problem-id "$PROBLEM_ID"
```

It prints only the JSON result on stdout. Add `--snapshots` to include each
full feedback snapshot. Diagnostics go to stderr as JSON. Exit code 2 is a
client or server startup failure, such as an uninitialized directory. Exit
code 3 is an MCP tool error. Exit code 4 is a Coach result with `ok: false`,
such as an unknown `problem_id`. Remove `$DEMO_ROOT` when you are done.

## Set a training scope

Policies can restrict topics, difficulties, or specific problem IDs.
They can exclude IDs, prefer topics, and set a shared daily allocation limit.
The unrestricted baseline is revision 0.

Read the current policy and its global `latest_revision` first:

```sh
python3.12 skills/algorithm-coach/scripts/coach.py capabilities
python3.12 skills/algorithm-coach/scripts/coach.py policy get
python3.12 skills/algorithm-coach/scripts/coach.py policy propose \
  --file examples/easy-arrays-policy.toml \
  --expected-revision 0 --submission example-policy-proposal
python3.12 skills/algorithm-coach/scripts/coach.py policy preview --proposal PROPOSAL_ID
```

The example uses `0` only for a workspace with no activated policy.
Use the actual `latest_revision` for every proposal and activation.
The date-effective `revision` can differ from this global concurrency version.

Inspect the exact proposed body, dates, hash, paused work, and fallback behavior.
Activation requires an explicit decision through the trusted host or direct CLI.
After approving that exact proposal, use its hash and the current global version:

```sh
python3.12 skills/algorithm-coach/scripts/coach.py policy activate \
  --proposal PROPOSAL_ID --accept-hash EXACT_PROPOSAL_HASH \
  --expected-revision 0 --submission example-policy-activation
```

Proposing or previewing does not activate a policy or publish a plan.
Omitting `effective_from` uses the next local training date.
Omitted scope fields inherit the policy resolved for that start date.
Omitting `effective_until` removes the end date; it does not inherit one.
An expired policy falls back to a prior applicable policy or the unrestricted
baseline. Preview that transition before approval.

Out-of-scope unfinished work and reviews stay visible as paused work.
Their feedback is unchanged. Feedback for an older attempt can still be recorded.
Published plans stay frozen and report any current policy conflict.
An activation that would conflict with published plans in its effective dates
is refused. Choose the next unpublished date or change the proposal.

`daily_count` limits a generated plan. A policy `max_daily_count` is a hard shared
limit for distinct daily allocations through planning and manual practice.
Manual practice does not use `daily_count` as a cap. The interview profile
limits combined allocations to six per day even without a policy limit.
See [policy rules and approval](docs/policies.md) for fields and examples.

## Add problem metadata

Preview the batch before importing it.

```sh
python3.12 skills/algorithm-coach/scripts/coach.py catalog preview \
  --file examples/catalog-extra.toml
```

If `data.import_allowed` is true, replace `HASH_FROM_PREVIEW` with
`data.payload_hash`. Check the receipt and read back the catalog.

```sh
python3.12 skills/algorithm-coach/scripts/coach.py catalog import \
  --file examples/catalog-extra.toml --submission example-catalog-import \
  --expected-hash HASH_FROM_PREVIEW
python3.12 skills/algorithm-coach/scripts/coach.py catalog
```

Imports accept curated metadata only: ID, title, difficulty, tags, and an official
LeetCode link. Existing IDs cannot be changed. Exact repeats are safe.
URL validation does not prove that metadata is correct or that a solution is AC.
No remote scraping, full statement, paid content, or practice record is imported.

The preview reports new, identical, and conflicting entries without writing.
Invalid input returns a validation error. A well-formed conflicting batch returns
`import_allowed: false`. The optional `--expected-hash` guard rejects changes to
the normalized batch. The write still checks live conflicts.

For discovery, the host Agent can search official sources and prepare this file.
The Python core has no network fetcher or model API dependency. A recommendation
request does not authorize import. Read the [catalog discovery workflow](docs/catalog-discovery.md)
for source checks, batch authorization, offline input, and Codex Desktop use.
Catalog expansion does not activate a policy or rewrite an already published plan.

## Correct feedback

Read the current revision before making a new change.
A correction is a new immutable revision. It keeps the previous record.

```sh
python3.12 skills/algorithm-coach/scripts/coach.py history --attempt ATTEMPT_ID_FROM_PLAN
python3.12 skills/algorithm-coach/scripts/coach.py feedback \
  --attempt ATTEMPT_ID_FROM_PLAN \
  --submission example-correction \
  --expected-revision 1 \
  --kind correction \
  --changes '{"result":"C"}'
python3.12 skills/algorithm-coach/scripts/coach.py receipt --submission example-correction
```

Do not retry a failed action with a new submission ID until its original receipt
has been checked. A timeout does not prove that a write failed.

## Installable Skill bundle

Use an absolute path to a new directory. The builder refuses to replace an
existing destination.

```sh
python3.12 scripts/packaging/build_skill.py --output /path/to/new/algorithm-coach
```

The output includes `SKILL.md`, the entry script, and the Python core.
It does not need the source checkout at runtime.
Add the output folder to a compatible host through its supported Skill mechanism.
This command does not install into any account or global Skill directory.

To include the built panel, run the [Web setup](#prepare-the-web-environment)
first and add `--with-web`. The builder verifies and copies the UI assets and
includes `requirements-web.txt`. Install the Web dependencies separately.

Configure the same private data directory in that host's tool environment.
If environment variables are unavailable, pass `--data-dir` before the subcommand.
Do not store private records inside the bundle.

## Commands

| Command | Purpose |
| --- | --- |
| `init` | Create the local workspace and save initial settings. |
| `plan` | Save or reuse a plan, or report why planning is blocked. |
| `show` | Read an existing plan. |
| `start-session` | Prepare a daily plan and start or reuse the local Web service. Use `--no-web` to skip startup. |
| `web status` / `web stop` | Inspect or stop the managed Web service for this workspace. |
| `feedback` | Append progress or a correction with a submission ID. |
| `history --attempt/--problem` | Read attempt revisions or a problem's practice evidence. |
| `receipt` | Check one submission. |
| `state` | Read weak areas and review state. Use `--summary` to omit individual attempts. |
| `config` | Read settings or update them with an expected revision. |
| `config --preview` | Preview proposed settings and problem selection without saving or allocating attempts. |
| `schedule show` | Show the saved time, scheduler expressions, next runs, and warnings. |
| `schedule check` | Compare a supplied daily rule or cron expression and timezone with saved settings. |
| `practice` | Start an explicit redo or review as a new attempt. |
| `catalog` | Read problem metadata and official links. |
| `catalog preview` | Validate and classify a batch without changing saved state. |
| `catalog import` | Append validated metadata from TOML or JSON. |
| `capabilities` | Read the supported local features and limits. |
| `policy get/history` | Read the effective policy, global version, or revision history. |
| `policy propose/preview/activate` | Prepare, inspect, and explicitly activate a scope policy. |
| `backup` | Write a consistent backup to a new destination. |
| `check` | Check database integrity, references, and stored checkpoint fields. |
| `rebuild-state` | Rebuild derived learning state from stored records. |
| `review evidence/status/submit` | Save code, inspect reviews, and save host analysis. Use `review status --pending` for pending or stale reviews. |
| `training-context` | Append researched framework, source, and selection context. |

Use `--help` for the exact options. These CLI commands return structured JSON
and keep training records local.

`check` reports `integrity_error` for missing or mistyped required fields in
stored learning checkpoints. See `error.details.invalid_fields` for the names.
When rebuilding learning state, `tokyo-interview-v1` reports
`checkpoint_rule_mismatch` for a missing or different `rule_version`.
Preserve the original store and follow the [recovery guide](docs/backup-restore.md).

## Feedback meanings

| Result | Meaning |
| --- | --- |
| A | Reported independent AC, without hints. |
| B | Reported AC after a hint. |
| C | Reported AC after reading an answer. |
| D | Attempted but not yet AC. |
| E | Deferred. It is not complete. |
| F | Skipped for this attempt. It is not complete. |

A–C are user reports. They are not verified judge results.
One A does not mean stable mastery. Review rules use separate attempts on separate
dates. Revisions of one attempt never count as several independent completions.
See [feedback semantics](docs/feedback-semantics.md).

## Test

Run the core and standalone Skill tests without third-party packages.
Use `-S` to skip loading site packages, as in CI.

```sh
python3.12 -S -m unittest discover -s tests -v
python3.12 scripts/checks/check_comments.py
python3.12 scripts/checks/check_docs.py
```

For the optional HTTP, MCP stdio, and chat host tests, use the shared `.venv`.
The `mcp-demo` extra includes the MCP SDK. The chat tests use scripted models
and need no API key. They run the demo and read it back through `read_history.py`.

```sh
python3.12 -m venv .venv  # Skip this line if .venv exists.
.venv/bin/python -m pip install -r requirements-web.txt -e '.[mcp-demo]'
.venv/bin/python -m unittest discover -s tests -v
```

See [Web verification](docs/web.md#verify) for the frontend and browser checks.

Tests use synthetic records in temporary directories.
They cover the local feedback loop, repeat submissions, corrections, plan reruns,
review rules, backup recovery, and the standalone Skill bundle.
These tests do not establish compatibility with every AI client or deployment host.

Every PR to `main` runs named syntax, logic, and documentation checks.
See [GitHub Actions and owner review](docs/github-actions.md) for job names,
local commands, repository rules, and the owner-authored PR exception.

## Architecture and next steps

The core is independent of the conversation and transport.
The CLI, HTTP API, and stdio MCP server call the same application service.
The SQLite database is the only authority for this local workspace.
Chat summaries and unsaved browser drafts do not change the training record.

See the [architecture](docs/architecture.md), [data model](docs/data-model.md),
[policy guide](docs/policies.md), [backup guide](docs/backup-restore.md),
[code reviews](docs/reviews.md),
and [local UI contract](docs/future-ui.md).

The optional React TypeScript forms and FastAPI adapter preserve the same attempt
IDs, feedback revisions, and receipts. The Web panel is local-only. It does not
include accounts, offline queues, plan generation, or policy editing.
A preview stdio MCP server exposes the plan, history, and feedback tools.
Remote Skill access, cloud authentication, and deployment are not implemented here.

## Open source boundary

Examples and tests contain synthetic records only.
The catalog stores problem metadata and official links. It does not include full
problem statements, paid material, or any user's chat history.
The runtime handles current-schema records only. Private maintenance tools and
format conversion scripts do not belong in the Skill bundle.

The code uses the [MIT license](LICENSE).
Third-party problem names and linked content remain third-party material.
See [contribution rules](CONTRIBUTING.md) and the [security boundary](SECURITY.md).
External metadata and runtime boundaries are listed in [third-party notices](THIRD_PARTY_NOTICES.md).
