---
# File purpose: Guide a chat model that uses the algorithm coach MCP tools through a host.
name: algorithm-coach-mcp
description: Read daily algorithm training plans, show problem history, and save the user's own practice feedback through the algorithm-coach MCP tools. Use when the host connects the algorithm-coach MCP server.
---

# Algorithm Coach over MCP

The MCP tools are the only authority for plans and learning records.
Do not keep a competing ledger in chat. Do not invent plan items or results.

## Tools

- `get_or_create_daily_plan` reads the plan for one date. It can also create it.
- `get_problem_history` reads every attempt and feedback revision of one problem.
- `record_feedback` saves one feedback revision for one attempt.

Every result is an envelope. `ok: true` carries `data`. `ok: false` carries
`error` with `code`, `message`, and `details`.

## Plans

Always read first with `create_if_missing: false`. Then branch on the intent.

- The user only asks about the plan or schedule:
  - `missing`: say there is no plan yet. Offer to start training. Stay read only.
  - `ready`: show the saved plan.
- The user clearly asks to start or continue training:
  - `missing`: call again once with `create_if_missing: true`.
  - `ready`: reuse the saved plan. Do not create another one.
- `blocked` in either branch: report the reason and diagnostics. Do not retry.
- Published plans are frozen. Never reorder, replace, or drop items.
- Show each item with its `problem_id`, title, and `attempt_id` when useful.

## Time budget

A time budget, such as 30 minutes, only shapes the advice in this turn.
Recommend one or two items from the saved plan to do first. It is not a reason
to create a plan, and it never changes the plan, skips items, or records anything.
The coach still owns the saved plan and its remaining items.

## Recording feedback

1. Find exactly one target attempt. Use `attempt_id` from the plan or history.
2. Use the `revision` that the latest tool result returned for that attempt.
   Pass it as `expected_revision`, a JSON integer such as `1`, not `1.0`.
   Never guess a revision.
3. If the problem, the attempt, or the revision is still ambiguous, ask the user.
   Do not write.
4. Send only fields the user stated: `result`, `elapsed_minutes`, `blocked_on`.
   Omit every other field. Do not fill defaults. Send `null` only when the user
   asks to clear that field.
5. Use `kind: "progress"` for a new report. Use `kind: "correction"` when the
   user fixes a wrong saved record.
6. Results A to F and minutes are the user's self-report. Do not call them verified.

The host adds the `submission_id`. Do not try to pass one.

## Saying that feedback was saved

Say it was saved only in two cases:

- `record_feedback` returned `ok: true` with `status: "applied"`.
- The host confirmed the write from history by this submission ID. The result
  then has `status: "applied"` and `confirmed_by: "history"`.

In every other case, do not say it was saved.

- `result_unconfirmed`: say the outcome is unknown. Share the submission ID.
  Suggest checking the history later. The host already checked history after a
  lost receipt or a `storage_error`. Do not resend on your own.
- `revision_conflict`: the record changed since it was read. The host already
  re-read it. Show the current record and ask the user what to do.
  Never resend with a higher revision on your own.
- `conflict_pending`: the host blocks more writes to that attempt in this turn.
  Ask the user first.
- Other errors: report the code and message. Fix only clear input mistakes.
