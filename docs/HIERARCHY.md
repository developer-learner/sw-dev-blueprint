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
   changes to a shared file in one packet. Use disjoint, inclusive,
   one-based line ranges from the same clean checkout. Give each change
   a self-contained instruction naming the target symbol, contract and
   observable result. Keep changes small enough to stand alone.
   Local dependencies go in `after`. Phases order groups within a file.
   Declare the original AC numbers for the file and for each change.

   **Leave task grouping to the EM.** Each change ID is indivisible.
   Describe distinct obligations separately even when they touch the
   same code. Define each narrow edit region once and reuse its name
   for related changes within it. The EM can group independent changes
   in the same region and phase or assign each separately. Keep separate
   regions when edits touch unrelated code. Never widen a region or
   omit a dependency just to allow grouping.

Example for a file with two constants on separate lines

```json
[
  {
    "chunk": "limits",
    "file": "src/limits.py",
    "ac": [1, 2],
    "regions": {"defaults": [1, 2]},
    "changes": [
      {"id":"minimum","region":"defaults","phase":1,"after":[],"ac":[1],
       "instruction":"Change the exported MIN_ITEMS default to 2. Keep its integer type."},
      {"id":"maximum","region":"defaults","phase":1,"after":[],"ac":[2],
       "instruction":"Change the exported MAX_ITEMS default to 20. Keep its integer type."}
    ]
  }
]
```

4. From the app root, set `BP` to this builder checkout. Run
   `python3 "$BP/scripts/hierarchy.py" render /path/to/inventory.json`.
   Copy the complete output once into the staged ERD delta in place of
   the ordinary verbatim briefs section. Rendering pins the current file
   bytes. Supply `sha256` in a packet to require a known baseline.
5. Review and freeze with the builder revision containing this workflow.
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
