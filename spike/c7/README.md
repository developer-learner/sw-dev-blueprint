# C7 measurement evidence (review only, not for merge)

Scripts that produced the C7 before/after numbers. They need two Blueprint
checkouts (baseline: latest `main`, or `0f9126c` for the original numbers; change: `c7/scheduler-plan-view`) and a
Nightshift checkout at `f27bfc7` for the workload.

    git worktree add /tmp/bp-base origin/main   # or 0f9126c
    git worktree add /tmp/bp-new  origin/c7/scheduler-plan-view
    python3 spike/c7/make_workload.py NIGHTSHIFT /tmp/tc /tmp/bp-base   # prints "plan ok"
    python3 spike/c7/equiv_schedule.py /tmp/bp-base /tmp/bp-new /tmp/tc  # 11 plan cases, all SAME
    python3 spike/c7/equiv_pass.py     /tmp/bp-base /tmp/bp-new /tmp/tc  # 8 task-state cases, all SAME
    python3 spike/c7/time_run.py /tmp/bp-base /tmp/tc 3                 # before
    python3 spike/c7/time_run.py /tmp/bp-new  /tmp/tc 3                 # after
    python3 spike/c7/mutants.py  /tmp/bp-new  /tmp/tc /tmp/bp-base       # 6 planted faults

`time_run.py` drives the scheduling pass of the task loop (the exact text
between the loop head and `[ -n "$NEXT" ] || break`, taken from each
orchestrate.sh) through a whole clean run: each pass's chosen task is marked
done and its fingerprint written, as the loop does after acceptance. It times
Blueprint's own work only: no model calls, no app tests.

Cloud result (4 vCPU, Python 3.13, 17 tasks, 18 passes):
baseline 71.9 / 72.9 / 73.2 s; change 14.3 / 14.4 / 14.5 s.
