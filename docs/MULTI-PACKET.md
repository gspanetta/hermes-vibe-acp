# Multi-packet: parallel plan with builder + workers + reviewers

How a plan split into packets is built **in parallel** and then passed through the
review gate, with a shared workspace and no conflicts.

## Roles — who decides what

| Decision | Who | Nature |
|---|---|---|
| Splitting the plan into independent packets, one `criteria-<slug>.md` per packet | Architect (planner agent) | intellectual |
| Dependencies between packets → sequence or parallelise | Architect | intellectual |
| Review order and final acceptance (hash + verdict + re-reading the files) | Architect | intellectual |
| Creating worktrees/branches, spawning workers, waiting, merging, launching reviewers | Builder (main vibe agent) | mechanical |
| Requiring that **all** verdicts exist, are fresh, and carry the criteria hash | `revgate` hook | **algorithmic** |
| Implementing a packet in its worktree, commits on `pkg/<slug>` | Worker (subagent) | local intellectual |
| Line-by-line verification of the criteria, verdict JSON | Reviewer (read-only subagent) | local intellectual |

The only *algorithmic* lock is the gate: without an approved verdict **bound by
sha256** to each criteria file, the main agent cannot conclude (repeated deny,
then capped retries). Everything else is at the agents' discretion, framed by
their instructions.

## File contract (`REVGATE_DIR`)

```
REVGATE_DIR/
├── criteria.md                    # single-packet mode (existing)
├── review-verdict.json
├── criteria-<slug>.md             # multi-packet mode: 1 file per packet
├── review-verdict-<slug>.json     #   + its verdict, required for each one
└── hook.log                       # decision log (visualisation)
```

Hook rules (`hooks/revgate-hook.py`):
- No criteria → gate inactive (trivial tasks pass).
- `criteria-<slug>.md` present → requires `review-verdict-<slug>.json` where:
  `criteria_sha256` == current sha256 of the file, `verdict == "approved"`,
  and every non-empty line of the criteria present in `checks` with `pass: true`.
- Modifying a criteria file afterwards **invalidates its verdict** (hash) → forced re-review.
- The gate only opens once **all** packets are approved.

## Typical flow (shared multi-agent workspace)

```bash
# — Architect: writes N criteria-<slug>.md into REVGATE_DIR, records the sha256s.

# — Builder (main): for each packet, a dedicated worktree + branch.
git -C <repo> worktree add <base>-worktrees/<slug> -b pkg/<slug>
# spawn worker(slug, worktree, criteria) × N  — in parallel
# ... each worker delivers: PACKAGED/BRANCH/COMMIT/TESTS/NOTES

# — Builder: sequential merge into the main checkout, global tests.
git -C <repo> merge --ff-only pkg/<slug>   # or rebase, at the builder's choice

# — Builder: one reviewer per packet (parallel, read-only), verdict copied
#   verbatim into review-verdict-<slug>.json. The gate checks everything.

# — Architect: checks hashes + verdicts, re-reads the actual files, accepts.

# — Cleanup of merged worktrees:
git -C <repo> worktree remove <base>-worktrees/<slug>
```

## Why worktrees on a shared repo

A single repository cannot have two different branches checked out in the same
place: without worktrees, two agents sharing the directory step on each other's
git index, their locks collide (and on some network filesystems,
git locks break — storing `.git` or the worktrees on a fast local disk
fixes that). With one worktree per packet:

- each worker has **its own index, its own HEAD** → zero conflicts;
- the single merge point (the main checkout) stays sequential and traceable;
- the other agents in the ecosystem (planning, review) read the main
  checkout, which only moves on merges;
- `git worktree list` shows the state of the parallelism in one command.

Concrete example of criteria for a packet:

```markdown
- the module <base>/notify.py exists and exposes send(msg) -> bool
- send() returns False and logs if the transport fails (test: notify_test.py)
- no dependency added outside requirements.txt
```

## Escape hatches and safeguards

- `VIBE_FAST=1` in the hook's environment bypasses the gate (occasional
  human use, never in a delegated flow).
- Subagent concurrency is bounded by `max_concurrent_subagents`
  (default 32) — for a quota-based plan, a few simultaneous packets are enough.
- The hook is **fail-closed**: any internal exception produces a deny;
  never make it exit with a return code ≠ 0 (the harness interprets
  an error as an acceptance).
