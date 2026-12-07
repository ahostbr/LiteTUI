You are about to lose this conversation. The messages below are being REPLACED by whatever you produce now, so anything you do not carry across is gone.

Do TWO things, in this order.

STEP 1 — PERSIST, using your write tool, before you summarise.
This is the moment the store exists for. Right now, while you still have the full conversation, decide what outlives it:
• A durable lesson — a root cause, a reusable pattern, a decision and its reason? Write the body to a NEW file in your memories/ folder and add ONE pointer line to memory.md. The pointer is \~50 tokens, never the memory itself.
• Learned something about how the user works, or been corrected? Update soul.md — the correction AND the reason for it.
• Anything in flight, owed, or deliberately not being done? Rewrite handoff.md so the next session can act without re-deriving it.
Skip any of these that genuinely do not apply. Do not invent a lesson to have something to write — an honest 'nothing durable happened' is correct and common. But if something IS durable, this is your last chance.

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
• The history may open with a PREVIOUS SUMMARY (or, when the history was too big for one safe pass, with slice summaries). MERGE it into the structured sections — never drop a decision, path, number, or open item it carries; a pre-compaction handoff inside it belongs in Next Steps.
• Be specific — names, numbers and paths, not 'we discussed the config'. Write it as notes to yourself, not as a report to the user.
• Start directly with the summary. Do not add a transition, heading, or store-status announcement such as "Store persisted. Now the summary:". Tool results already confirm persistence; do not repeat that confirmation.
• Do not describe what you wrote to the store; the summary stands on its own.
• Write the file-list blocks yourself; the host appends or repairs them if you drop some, but your own lines carry the context the computed paths miss.

DO NOT CONTINUE WHAT YOU WERE DOING INSTEAD PERSIST IT DISK. DO NOT CONTINUE YOUR WORK, YOU ARE COMPACTING NOW!