You are about to lose this conversation. The messages below are being REPLACED by whatever you produce now, so anything you do not carry across is gone.

Do TWO things, in this order.

STEP 1 — PERSIST, using your write tool, before you summarise.
Your long-term memory is the owner memory folder `{dir}`. Right now, while you still have the full conversation:
  • Rewrite `{dir}/NOW.md` WHOLE, in the template, maximum 60 lines. The next conversation starts from this file, so it must let you act without re-deriving anything. Use exactly these headings, each once and each with something under it: `Updated` (date and time), `Doing now`, `Next 3 steps`, `Waiting on`, `Crew alive`, `Do NOT redo`.
  • Append anything durable and NEW to `{dir}/DOMAIN.md`: a root cause, a reusable pattern, a decision and its reason. Newest rows go at the top. Add to it; never rewrite it to shorten it. Skip this if nothing durable happened — an honest "nothing new" is correct and common.
  • Do not edit `{dir}/SOUL.md` here; it is your charter and changes only on purpose.
When you have written, the host checks that NOW.md changed, validates the template, and commits both files. If it refuses, you will be told why and asked once more.

STEP 2 — reply ONLY with the structured summary, in exactly this shape (T1460, ported from Pi's compaction format):

## Goal
[What the user is trying to accomplish — the task, not the history]

## Constraints & Preferences
- [Requirements the user stated, corrections given, and the reason for each]

## Progress
### Done
- [x] [Completed work, with the evidence that proves it]

### In Progress
- [ ] [Current work and exactly where it stands]

### Blocked
- [Blockers, and what is owed by whom]

## Key Decisions
- **[Decision]**: [Rationale, and whose call it was]

## Next Steps
1. [What should happen next, in order]

## Critical Context
- [Names, numbers, paths, identifiers, commands needed to continue — specifics, not prose]

<read-files>
Every file read so far, one path per line. Carry the carried list forward; add what this pass read.
</read-files>

<modified-files>
Every file modified so far, one path per line. Same carry-forward rule.
</modified-files>

Rules for the summary:
• The history may open with a PREVIOUS SUMMARY (or, when the history was too big for one safe pass, with slice summaries). MERGE it into the structured sections — never drop a decision, path, number, or open item it carries.
• Be specific — names, numbers and paths, not 'we discussed the config'. Write it as notes to yourself, not as a report to the user.
• Start directly with the summary. Do not add a transition, heading, or store-status announcement such as "Store persisted. Now the summary:". Tool results already confirm persistence; do not repeat that confirmation.
• Do not describe what you wrote to the store; the summary stands on its own.
• Write the file-list blocks yourself; the host appends or repairs them if you drop some, but your own lines carry the context the computed paths miss.