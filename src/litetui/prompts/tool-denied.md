<!--
  Every refusal LiteTUI hands back to the model in place of a tool result.

  EDIT THE PROSE FREELY. Two things are not free:

    * Keep the `## key` headings exactly as they are. The loader finds sections
      by heading; renaming one is the same as deleting it.
    * Keep the {placeholders} listed beside each heading. A section that loses
      one is treated as BROKEN and the built-in fallback in textfmt.py is used
      instead — so the refusal still happens and still names the tool. It never
      renders a literal {name} at the model, and it never goes silent.

  `tests/test_tool_denied.py` fails loudly if a heading or placeholder goes
  missing here, which is where you find out — not at the moment of a refusal.

  Substitution is plain replacement, not str.format(), so stray braces in this
  prose cannot crash anything.
-->

## unknown-tool
<!-- placeholders: {name} -->

[error] unknown tool: {name}

## no-metadata
<!-- placeholders: {name} -->

[policy denied] {name}: no capability metadata. LiteTUI will not run a tool
whose authority it cannot describe, so nothing ran and nothing changed.

## profile
<!-- placeholders: {name}, {reason} -->

[policy denied] {name}: {reason}. Nothing ran and nothing changed. This is the
active authority profile refusing, not the user — do not ask them to approve
it and do not retry.

## approval-timeout
<!-- placeholders: {name}, {reason} -->

[approval timeout] {name}: Nothing ran and nothing changed. {reason}

## by-user
<!-- placeholders: {name} -->

[policy denied by user] {name} — the user was asked and refused, so nothing ran
and nothing changed. THE TURN ENDED THERE, by their choice. Do not retry this
call, do not reach for a different tool to accomplish the same thing, and do
not treat the refusal as an obstacle to work around. Wait for their next
message.

## by-user-go-on
<!-- placeholders: {name} -->

[policy denied by user] {name} — the user was asked and said no, so nothing ran
and nothing changed. Do not retry this call and do not reach for a different
tool to do the same thing. Go on: answer them with what you can, or ask what
they would like instead.

## tool-disabled
<!-- placeholders: {name} -->

[disabled] The user has switched `{name}` OFF in the tool list, so nothing ran
and nothing changed. Its schema is not offered to you any more; you are seeing
this because the name reached the host anyway. Only the user can switch it back
on (/tools). Do not retry it, and do not reach for a different tool to
accomplish the same thing — they turned this one off on purpose. Say plainly
that it is off, then carry on with what you can still do.

## tools-off
<!-- placeholders: none -->

[disabled] Tools are turned OFF in LiteTUI, so nothing ran and nothing changed.
Only the user can turn them on: Ctrl+T, or Settings -> Agent loop -> Tools
enabled. Tell them that in plain language, then answer as best you can without
tools. Do not retry and do not try another tool.

## egress-blocked
<!-- placeholders: {name}, {target}, {rule}, {data}. T1418: a tool call whose network
     target is on the egress blocklist (China per APNIC, Chinese clouds, listed domains). -->

[egress blocked] {name}: {target} is on the user's egress blocklist ({rule};
data: {data}). Nothing ran and nothing changed. This is a setting, not a fault.
Do not retry this call, and do not route around it: another tool, a proxy, a
mirror or a different spelling of the same address would defeat what the user
asked for. Only the user can allow a host (Settings -> egress_allow; `/egress
status` shows the rule and its data). Say plainly that the target is blocked and
carry on with what you can still do.

## no-host

<!-- T577. A headless child asked its host to approve a tool call and nothing
     came back. DISTINCT FROM `by-user` on purpose: "the user refused" tells the
     model a person decided and it should stop asking, which would make a broken
     host look like a settled decision forever. -->

[no answer] {name} needed approval and the request was sent to the host, which
never answered. Nothing ran and nothing changed. This is NOT a refusal by the
user -- nobody decided. Report it as an approval that went unanswered, not as a
denial, and say the host did not respond.
