# How we worked

A short note on the operating pattern between Jess (researcher) and
Claude (implementer/synthesizer) on this project. Sharing in case it's
useful to others running open-ended research with an LLM in the loop.
Quotes below are verbatim from the actual session transcripts.

## Roles

- **Researcher provides taste and trajectory.** What question are we
  actually answering. When the artifacts have drifted from the
  question. What "result" means here. External context the model
  cannot have — in our case, a hallway conversation with Aphyr and an
  unpublished Bugbash brief.
- **Claude provides breadth and implementation.** Encodings, property
  tests, API shapes, discovery cascades, bookkeeping, doc structure.

The collaboration mode was set on day one:

> *"let's expand and chat more about these opens — for each open item,
> present a brief 'what this is / why it matters', potential
> alternatives, and a recommended path. I'm out of my depth on this
> stuff so you'll need to bring me along"*

That framing — researcher steers, model brings context and breadth —
held for the full project. The researcher did not write code. The
model did not pick the research question.

## Four disciplines that compounded

1. **Red-team every strong claim.** Introduced day two:

   > *"have a critique agent review our PLAN.md and find potential
   > places where this experiment plan may not make sense"*

   Hardened a few days later into a standing rule:

   > *"let's have a context-free subagent attempt to critique our
   > results as aggressively as possible. Have it be extremely
   > skeptical of success... Let's see if it can break our apparent
   > success so far."*
   >
   > *"Let's invoke red-team no matter what the result was — we want
   > a skeptical analysis of our findings. The agent should attempt to
   > disprove the hypothesis of the experiment's result."*

   In ten days this caught roughly ten real bugs and forced two
   reframings. Output lives in `docs/red-team/RED_TEAM_*.md` — one file
   per round, hostile by construction.

2. **A scribe agent maintains a context-free narrative.** Introduced
   on day two as well:

   > *"There's one more parallel agent I want us to run during all our
   > execution work — it's an explainer agent... it will explain what's
   > happening and what we've learned during the experimentation, in
   > layman's terms. Assume the layman doesn't have a deep
   > understanding of what we're up to."*

   Reinforced when the document started to drift inward:

   > *"STATUS is becoming messy, 'where we are right now' assumes the
   > reader has been reading the history or prior updates — keep that
   > context-free please."*

   `STATUS.md` is rewritten by a separate agent whose only job is to
   tell the story to a layman, in 600 words, without assuming the
   reader followed prior entries.

3. **Hypotheses tracked as a live registry.** This one came as a
   throwaway question that turned out to be load-bearing:

   > *"red-team aggressively to invalidate our hypotheses. Track those
   > hypotheses also somewhere — are we doing that?"*

   We were not. After that message, every claim got an entry in
   `HYPOTHESES.md` with a status (`OPEN / UNDER ATTACK / SUPPORTED /
   WEAKENED / OVERTURNED / RETIRED`). Red-team verdicts moved status.
   Retired hypotheses stayed visible, reframed.

4. **Orchestrator doesn't write code; subagents do, in worktrees.**
   Introduced when the researcher saw the orchestrator session start
   editing source files at the Phase 2 boundary:

   > *"we also don't want to write code directly in this orchestrator
   > session with you and me, we want to structure work through
   > progressive expansion/ablation turns with subagents working via
   > experimenter/red-teamer"*

   From that point on, each unit of work — an experimenter building
   something, a red-teamer attacking it — ran in an isolated git
   worktree as a subagent. The orchestrator integrated branches and
   decided what to dispatch next.

## The pivot ritual

The two pivots that shaped the project both came from the researcher
pushing back, not from the model proposing. The first happened after
two parallel context-free reviews of the converged Chapter-1 oracle:

> *"it looks like while we made something interesting, we didn't
> fundamentally add set theoretics as an improvement to the graph
> resolver that Elle implements, is that right? If that's the case,
> what did we miss?"*

The second arrived with external context the model could not have:

> *"I'd hope to add a 'experiment guider' or something that can
> enable jepsen to attempt to generate more evidence to close
> potential opens. Is that reasonable?"*

Both moments could have decayed into improvised verbal direction. The
rule that prevented that:

> *"oh hangon — before you leap, let's write things down about this
> conversation first and adjust our hypotheses and plan"*

New direction goes into `HYPOTHESES.md` and a fresh plan doc *before*
dispatch. Then run.

## What this didn't require

No agile rituals. No standups. No tickets. The four artifacts above
were the project management. A red-team verdict moved a hypothesis;
that moved the next dispatch; that produced a journal entry. The loop
ran itself.

## One-line takeaway

The model is much better at building than at deciding what's worth
building. Keep the human firmly on direction and editing; let the
model run on implementation, bookkeeping, and adversarial review of
its own work.
