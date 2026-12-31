# Hierarchical planning V1

Use this optional workflow for a complete milestone editing existing files.
The usual flat workflow stays the default. The same role settings select
the EM and coder. The TPM can be any agent or person who can supply the
approved handoff. Night Manager keeps its existing job and release flow.

## Prepare a milestone

1. Capture the user's intent and expected outcomes. Split the work by
   functional responsibility. Resolve interfaces, compatibility, failure
   behavior and shared ownership before handoff. Check the inventory
   against the original acceptance criteria and the source. A missing
   requirement cannot be detected from an internally consistent list.
2. Prepare normal tests, contracts, PRD and ERD delta. Include the file
   dependency graph and test owners required for mechanical synthesis.
   Each file is one acceptance task. Put cross-file dependencies in the
   file graph. Place cross-file tests on the last relevant consumer.
3. Supply one packet per editable file in a JSON array. Consolidate
   changes to a shared file in one packet. Prefer **function-level
   regions** (disjoint, inclusive, one-based line ranges covering the
   relevant function or cohesive block from the same clean checkout) and
   **behavioural engineering obligations**. Give each change a
   self-contained instruction naming the target symbol, contract and
   observable result. Keep changes small enough to stand alone. Local
   dependencies go in `after`. Phases order groups within a file.
   Declare the original AC numbers for the file and for each change.

   **Do not write code in the inventory.** Explicitly prohibited in
   `instruction` fields: implementation statements, local variable
   declarations, patches, and line-by-line pseudocode. Permitted:
   architecture, shared data contracts, interface signatures, and
   required behavioural invariants.

   **Leave task grouping to Blueprint's scheduler.** Deterministic
   grouping is the default (`SWBP_HIERARCHY_SCHEDULER=em` opts into
   experimental LLM EM grouping). Each change ID is indivisible.
   Describe distinct obligations separately even when they touch the
   same code. Define each function-level edit region once and reuse its
   name for related changes within it. Blueprint groups compatible
   independent changes in the same region and phase in topological
   order. Keep separate regions when edits touch unrelated code. Never
   widen a region or omit a dependency just to allow grouping.

### Sharing a contract across changes

For a shared interface, pass an object with `contracts` and `packets`
to the same render command. The original array form still works when
nothing is shared. Define each signature, data shape or invariant once.
List its ID in `uses` for each producer and consumer, including those in
other files. Keep test pins and the normal application contracts in
`contracts.json`. This registry belongs to the ERD delta.

The example shares one contract between two changes.

```json
{
  "contracts": {
    "item-count": "Item limits are inclusive whole numbers. Both exports use the same unit."
  },
  "packets": [{
    "chunk": "limits",
    "file": "src/limits.py",
    "ac": [1, 2],
    "regions": {"defaults": [1, 2]},
    "changes": [
      {"id":"minimum","region":"defaults","phase":1,"after":[],"ac":[1],"uses":["item-count"],
       "instruction":"Change the exported MIN_ITEMS default to 2. Keep its integer type."},
      {"id":"maximum","region":"defaults","phase":1,"after":[],"ac":[2],"uses":["item-count"],
       "instruction":"Change the exported MAX_ITEMS default to 20. Keep its integer type."}
    ]
  }]
}
```

Blueprint freezes the definitions once and includes referenced text in
each consuming task's fingerprint. It sends each contract once per group
and counts it against the brief budget. Repairs receive contracts for the
affected regions, or the whole file when the diagnostic has no location.
A missing reference or oversized individual brief requires TPM correction.

The freeze gate and runtime check inspect decoded instructions and contract
text. Clear supplied code, such as an inline guard, variable declaration
with initializer, or patch, stops the build unless covered by an existing
file-specific supplied-code approval. Ambiguous instructions produce a
review warning. The closing audit checks the frozen inventory against
the committed task fingerprint. Treat findings as review signals. A clean
scan cannot establish independent authorship of every design choice.

### Stage and run

1. From the app root, set `BP` to this builder checkout. Run
   `python3 "$BP/scripts/hierarchy.py" render /path/to/inventory.json`.
   Copy the complete output once into the staged ERD delta in place of
   the ordinary verbatim briefs section. Rendering pins the current file
   bytes. Supply `sha256` in a packet to require a known baseline.
2. Review and freeze with the builder revision containing this workflow.
   Use normal orchestration on that revision. A flat milestone needs no
   generated section. Never switch modes in the middle of an active job.

## Execution and review

Blueprint validates every packet and deterministically groups compatible
independent items in the same region and phase in topological order
before coding (set `SWBP_HIERARCHY_SCHEDULER=em` to opt into experimental
LLM EM grouping). Each change appears once and is validated by the same
invariants in both modes. Inspect `.em-archive/hierarchy-<version>/` for
the generated schedule (and prompt, reply, log, and model metadata in
`em` mode).

Each coder call gets the current file and its own instructions. Groups
run serially. Blueprint checks the edited region, shifts remaining line
ranges, and commits each accepted edit with its own model evidence.
The normal lint and mapped tests run at the file boundary. Automatic
tidying is off to avoid writing outside the assigned region. An edit
retry stays in its assigned region.
After all groups have applied, a file acceptance retry can correct any
assigned region in that file. Lines between regions remain protected.
Exhausted retries or a failed final verdict go to TPM review. Use the
regular freeze process for corrections.

Judge a run by first-pass success, retries and escalations, observed
behavior against the original request, then elapsed time and model usage.
Use the normal Blueprint verdict and call telemetry. Keep the independent
product check even when the automated suite is green.
