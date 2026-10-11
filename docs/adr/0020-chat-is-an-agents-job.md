# ADR-0020: Chat is an agent's job; PPMA is its memory and observes the conversation

- Status: Accepted (2026-10-11, #71)
- Date: 2026-10-11
- On acceptance, supersedes: ADR-0009's "two entrances" bullet and ADR-0018 §7's converse exception

## Context

PPMA is a management agent, not a companion. It sees events, keeps a space's living memory, and
outputs decisions as commands. A chat is a different thing: an open-ended dialogue with a user.
Putting a chat loop inside PPMA would drag the conversation through intake, surface and action
gates that were built for events and decisions. The founder's principle is plain: if the user
wants to chat, PPMA lets a connected goal-oriented agent the user chose do the chatting, with PPMA
as that agent's memory pool. PPMA must not insert wait queues or decision gates in front of a chat,
because those only cause needless failures. The only gate PPMA keeps is observation: the
conversation and the agent's actions are observable events that move PPMA's state like any others.

We considered owning a chat loop and rejected it: it duplicates what mature agent tools already
do, and it would make PPMA's decision core wait on a user mid-sentence.

Two earlier decisions assumed PPMA itself would talk to the user. ADR-0009 kept a converse
entrance because user questions need an answer while event handling does not ("two entrances").
ADR-0018 §7 made the converse turn the one trigger that always gets an answer, even when no hub
changed. ADR-0019 split intake from action and made every `user.request` surface, but left chat to
this ADR. A chat turn routed through the request path would also be acted on twice: once by PPMA
as a `user.request` and once by the chat agent the user is actually talking to.

## Decision

1. **PPMA runs no chat loop, and puts no queue, approval or decision gate in front of a chat.**
   When the user wants to chat, a goal-oriented agent the user chose — Claude Code, opencode, or a
   chat app on a model API — runs the conversation.
2. **PPMA is that agent's memory pool, read-only.** The agent reaches memory views, `explain`, and
   a new additive **recall** read route (query → relevant active items with provenance; ADR-0016's
   "index replicas, return items") through an MCP server, the generic bridge ADR-0005 anticipates.
   Agents cannot write memory.
3. **The only gate is observation.** The chat host is an app with a manifest. It posts each turn
   and each action the agent took as app-namespaced events on `/messages` (for example
   `<chatapp>.turn_recorded`, `<chatapp>.action_taken`). Intake handles them like any event: user
   statements in them can be user assertions (ADR-0016 §3); state moves; action may react to the
   resulting surface like any other change.
4. **A turn addressed to the chat agent is observation, not a `user.request` to PPMA.**
   The chat agent owns the effects requested in that turn. Intake may learn explicit assertions
   and preferences from the conversation, but an observed imperative, plan or tool intent is not
   authorization for PPMA to execute it or proof that an app record exists. Action must not issue
   a command duplicating an effect owned by the chat agent, including while it is pending.
   - The host records effect ownership with the turn, before executing its app effects, and
     reports action progress (`pending`, `succeeded`, `failed` or `cancelled`) with a stable
     operation identity and the intended effect in its declared event payload. Event
     `causation_id` links these observations to the recorded turn; successful action observations
     include references to the resulting app records/events so intake can correlate them with
     the apps' own facts. This is app payload data, not a new reserved message type.
   - Missing or delayed progress is not permission to take over. Failure or cancellation also
     does not delegate the effect to PPMA; a separate explicit `user.request` is required for
     that handoff. Recording only a turn still cannot authorize a duplicate command.
   - The agent's effects go through the apps' own interfaces as the user's actions, subject to
     each app's confirmations. The apps report the resulting facts and remain authoritative
     for their records. Those facts may prompt distinct proactive work by PPMA; ownership
     excludes the same effect, not all reactions to the conversation or its consequences.
   Excluding `user.request` prevents duplicate request routing; the ownership rule above is
   also required to prevent the race between chat-agent execution and PPMA's action phase.
5. **PPMA never replies in chat.** What PPMA wants to tell the user is a command to an app, as
   always.

## Consequences

- Contract changes (after the 2026-10-16 demo): add the recall route (additive); deprecate
  `/converse`; removing it and the `converse.*` frames later is a MINOR bump with a CHANGELOG
  entry. The demo uses no chat.
- On acceptance this supersedes ADR-0009's "two entrances" bullet and ADR-0018 §7's converse
  exception; invariant 2 (one ingestion path) then has no exception.
- Agents get read-only memory through the MCP bridge ADR-0005 already anticipates; no new south
  port is needed for chat.
- Open question (belongs to the existing auth question): which agents may read a space's memory.
