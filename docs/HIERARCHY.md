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
file-specific supplied-code approval. For Python, which has no declaration
keyword, one `return`, `raise` or branch set out as code, two assignments
set out as code, or two backticked statements that include a `return`,
`raise` or branch count as supplied code. One backticked assignment can
still state an invariant; data shapes, signatures and lines the file
already holds stay allowed. The same check guards EM corrective briefs and
L3/L4 TPM assistance. Ambiguous instructions produce a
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
If ordinary coder repair strikes are exhausted before the hard file retry
ceiling (`SWBP_HIERARCHY_MAX_RETRIES`, default `6`), Blueprint invokes
bounded LLM EM escalation before escalating to the TPM.

## Intelligent EM escalation and corrective recovery

1. **Trigger and bounds:** When a hierarchical file task exhausts
   `MAX_TASK_STRIKES` on ordinary repair (and has not hit the hard
   `SWBP_HIERARCHY_MAX_RETRIES` ceiling), Blueprint consults the EM in a
   fresh context (`--stage em_diagnosis`). By default each file task is
   permitted at most one LLM EM intervention
   (`SWBP_HIERARCHY_MAX_EM_INTERVENTIONS=1`). Routine hierarchical groups
   never consume corrective or EM escalation budgets, and recursive
   EM-to-EM escalation is forbidden.
2. **Grounded diagnosis:** The EM receives the frozen obligations, shared
   contracts, current accumulated source, approved current region bounds,
   original group assignments, validation failure evidence, failing test
   excerpts, and prior diff. It chooses one verdict (`coder_error`,
   `brief_wrong`, `decomposition_wrong`, `contract_or_test_wrong`,
   `transient_or_environmental`, or `insufficient_evidence`) without
   forcing `brief_wrong` for plain coder errors.
3. **Mechanical pre-execution validation:** Before any corrective brief
   runs, `scripts/hierarchy_recovery.py` validates the entire diagnosis
   and corrective plan against
   `scripts/schemas/hierarchy-diagnosis.schema.json`:
   - `code_quote` (if present) must exist in the current source (diagnosis only).
   - Every corrective brief must have a unique `id`, target only the
     approved `file` and an approved `region`, fit within Blueprint's
     brief budget, and reference only existing contracts.
   - All diagnosis `reason`, `brief`, and `completion_condition` text is
     checked with the shared `scripts/finished_code.py` authorship
     evaluator (`hierarchical_findings`); supplied implementation code,
     patches, or attempts to alter frozen contracts/tests reject the
     plan before execution.
4. **Sequential corrective execution:** Approved corrective briefs run
   sequentially in fresh coder contexts (`--stage coder_corrective`)
   against the accumulated source with deterministic shared-contract
   delivery and immutable region-state tracking (`original_regions` and
   `baseline_sha` remain preserved; current `regions` shift atomically
   after each accepted edit). Legitimate `=== NO CHANGES ===` replies are
   permitted and recorded as `no_changes` without bypassing final
   whole-file acceptance. Each corrective brief gets at most
   `SWBP_HIERARCHY_CORRECTIVE_MAX_STRIKES` (default `2`) attempts within
   D-260's `repair-budget.json` hard cap (`6` failed coder attempts per
   file).
5. **Checkpoints, resume, and final TPM escalation:** State in
   `.pipeline-state/hierarchy-<version>/<task_id>` tracks `stage`
   (`coding`, `repair`, `em_diagnosis`, `corrective`, `acceptance`,
   `tpm_escalated`), `em_interventions`, `corrective_plan`,
   `corrective_index`, `corrective_results`, and `recovery_history`.
   Resuming a run continues at `corrective_index` without repeating
   completed briefs or resetting exhausted budgets. Architectural
   conflicts (`contract_or_test_wrong`), `insufficient_evidence`,
   unrecoverable `decomposition_wrong` (`escalate_to_tpm: true`), or
   failed corrective recovery package the full diagnosis and recovery
   summary into `.pipeline-state/escalations/<task_id>/bundle.md` for
   TPM review.
6. **Environment verdicts:** `transient_or_environmental` halts for the
   operator and spends no EM intervention, so a re-run after a real
   environment repair can still recover. The state counts these verdicts
   (`environment_verdicts`); a second one for the same task and spec is
   escalated to the TPM as `repeated-failure` rather than halting again
   with a fresh EM consult.

## Stage-specific reasoning profiles and structured output

`scripts/llm-call.sh` accepts `--stage <stage>` (`coder_routine`,
`coder_repair`, `em_diagnosis`, `coder_corrective`, `em_plan`) and
`--structured-output <backend|prompt|auto>`. In
`~/.config/sw-dev-blueprint/model-profiles.toml`, stage tables under
`["<model>".stages.<stage>]` override only the specified keys while
preserving base inference parameters (`temperature`, `extra_body`, etc.)
and remaining backward-compatible with legacy profiles and non-reasoning
models.

When `--structured-output auto` is used (the default for `em_diagnosis`,
overridable via `SWBP_EM_STRUCTURED_OUTPUT` or profile
`structured_output`), `llm-call.sh` omits backend `response_format`
`json_schema` whenever reasoning is enabled (so backends such as oMLX do
not suppress thinking) and relies on prompt-enforced JSON plus strict
external schema validation.

Recommended Muse example for `~/.config/sw-dev-blueprint/model-profiles.toml`:

```toml
["Muse-Glimmer-1.5-30B-QAD-INT4-MLX-4bit"]
temperature = 0.6
enable_thinking = false
reasoning_effort = "none"
thinking_budget = 0
max_output_tokens = 8192

["Muse-Glimmer-1.5-30B-QAD-INT4-MLX-4bit".stages.coder_routine]
enable_thinking = false
reasoning_effort = "none"
thinking_budget = 0

["Muse-Glimmer-1.5-30B-QAD-INT4-MLX-4bit".stages.coder_repair]
enable_thinking = true
reasoning_effort = "high"
thinking_budget = 8192
max_output_tokens = 12288

["Muse-Glimmer-1.5-30B-QAD-INT4-MLX-4bit".stages.em_diagnosis]
enable_thinking = true
reasoning_effort = "high"
thinking_budget = 8192
structured_output = "prompt"
max_output_tokens = 12288

["Muse-Glimmer-1.5-30B-QAD-INT4-MLX-4bit".stages.coder_corrective]
enable_thinking = true
reasoning_effort = "high"
thinking_budget = 8192
max_output_tokens = 12288
```

## Telemetry and backward compatibility

Call metadata (`.meta` and `.measurement/llm-telemetry.jsonl`) records
`stage`, `structured_output_mode`, requested reasoning settings,
server-reported `reasoning_tokens`, and `reasoning_verified` (`true`
only when backend usage reports `reasoning_tokens > 0`). Private
`reasoning_content` text is never persisted. `scripts/metrics-report.py`
preserves existing aggregate `model_usage` and TSV columns for Night
Manager compatibility while adding `stage_usage`, `hierarchy_recovery`,
and durable `role_failures` summaries.

## Progressive intervention, role accountability, and durable logging

1. **Recovery `NO CHANGES` safety:** When corrective recovery resumes
   normal group execution, `scripts/hierarchy.py` accepts `=== NO CHANGES ===`
   (or an unchanged file) for an unfinished group **only** when
   `em_interventions > 0` and an applied corrective edit (`status == "applied"`)
   modified that exact group's region. Remaining groups are never skipped,
   and ordinary runs or groups whose region was not touched by corrective
   recovery still fail closed with `"missing edit"`.
2. **Intervention ladder (`L0`–`L5`):** Every task starts at `L0` (normal
   independent execution, zero extra model calls) and escalates only after
   demonstrated downstream failure: `L1` coder self-repair, `L2` bounded EM
   diagnosis and behavioural corrective recovery, `L3` TPM handoff
   correction, `L4` TPM enhanced engineering guidance (mechanically checked
   for no implementation code via `scripts/finished_code.py`), and `L5`
   TPM-supplied implementation code (strictly gated on prior CEO D-319
   approval in `.pipeline-exceptions.jsonl`, never self-approved).
3. **Durable role-failure log:** `.measurement/role-failures.jsonl`
   survives success teardown (`rm -rf .pipeline-state`) and records
   structured failure origins (`TPM_DEFECT`, `EM_LIMITATION`,
   `CODER_LIMITATION`, `BP_LIMITATION`, `ENVIRONMENT_FAILURE`,
   `UNRESOLVED`), append-only reclassifications, intervention levels, and
   revision candidates. The highest intervention level reached remains
   visible in `scripts/metrics-report.py` and the closing report even when
   the milestone eventually passes.

Judge a run by first-pass success, retries and escalations, observed
behavior against the original request, then elapsed time and model usage.
Use the normal Blueprint verdict and call telemetry. Keep the independent
product check even when the automated suite is green.

## Operations, preflight, per-job budgets, and rollback

- **Opt-in by default:** Flat milestones remain the default workflow. A
  milestone uses hierarchical execution only when `ERD-DELTA.md` includes a
  `SWBP-HIERARCHY-V1` section generated by `scripts/hierarchy.py render`.
- **Staged contracts alignment:** Pass `--contracts /path/to/contracts.json`
  consistently to both `scripts/hierarchy.py render` and
  `scripts/validate-plan.py --check-finished-code`. When omitted, `render`
  auto-layers a sibling `contracts.json` in the inventory directory.
- **Local TPM handoff preflight:** Before queuing or VM execution, run:
  `python3 scripts/hierarchy.py preflight <handoff_dir> --app-root <app_dir>`.
  This checks inventory region bounds (including unintended omission of final
  closing lines) and browser-test inline `style="..."` usage against the
  application's actual `Content-Security-Policy` headers (~50 ms locally).
- **Per-job run budgets:** Pass `SWBP_RUN_BUDGET=<seconds>` to `scripts/vm-sync exec`
  (or `--run-budget <seconds>` in Night Manager). Budgets are isolated to that
  invocation and never modify VM shell profiles (`~/.profile`).
- **Same-job resume:** On `resume --spec-folder`, `scripts/hierarchy.py prepare`
  checks live completion state and `.pipeline-completions.json` before baseline
  source hashes, preserving intact completed tasks while still rejecting
  tampered or invalidated files.
- **Rollback:** To revert to flat-only Blueprint behaviour without data loss,
  omit `SWBP-HIERARCHY-V1` from `ERD-DELTA.md` (no code change needed) or
  `git revert -m 1 <merge_commit>` on `main` after any coordinated integration.

