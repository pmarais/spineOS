# The kernel: slice 1, the record

This branch (`redesign`) holds the first slice of the redesign: one log, one write path, one commit for each line. The specification is the review of 11 to 16 November 2026, sections 4, 12 and 14.

**Status.** Built: `new`, `log`, `show`, `show --record`, `find`, `seed --demo`. Not built: `update`, `send`, `sync`, the intake in `seed`, modules, hooks, skills. The other files in this repository (`README.md`, `AGENTS.md`, `SPINE.md`, `docs/`, `modules/`, the `seed` skill) still describe the old product. Later slices replace them.

## Try it

```
git clone <this repository> && cd spineOS && git switch redesign
python3 spine/spine.py seed --demo        # builds demo/, a git repository of its own
cd demo
python3 ../spine/spine.py show            # the worklist
python3 ../spine/spine.py show 0001       # one workspace: promise, position, drafts
python3 ../spine/spine.py show 0001 --record
python3 ../spine/spine.py find deposit
python3 ../spine/spine.py log 0001 "Home page built." --set next="Build the menu page."
git log --oneline                         # the same history, with no model running
```

The demo is built from `spine/fixtures/demo.json`. Its dates are relative to today, so it does not age. Every name and amount in it is invented.

Tests: `python3 tests/test_record.py`. Python 3.9 or later and git. No other dependency.

## The verbs

| Verb | What it does |
|---|---|
| `new <name>` | Creates `workspaces/NNNN_<name>/log.jsonl` with its first line. The first `new` also creates workspace 0000, which holds the list of stages |
| `log NNNN "<text>"` | The only write. Options: `--set key=value` (repeat it; `consent.training=no` sets one key of an object), `--kind`, `--ref <id or 4-character handle>`, `--file <path in the workspace>`, `--data '<JSON object>'`, `--via`, `--text-file <path or ->` |
| `show NNNN` | The fold of one workspace: promise, money, stage, next step, open drafts, the last three lines |
| `show` | The worklist, ranked by the fold: drafts that wait, acts with an unknown result, due dates, work with no line for 7 days. Closed workspaces are left out |
| `show NNNN --record` | Every line with the commit that added it, then the check: lines removed, lines changed, lines with no commit of their own |
| `find <words>` | Every line, in every log, that holds all the words. `--full` prints each text whole |
| `seed --demo` | Builds the demo spine. `--to <folder>` puts it elsewhere |

Every verb takes `--json` and then prints one JSON result. A refusal prints `REFUSED:` and the reason, and ends with code 2.

## The line

```json
{"v":1,"id":"01a1e427647e-p8o4","ts":"2026-11-16T11:41:07Z","by":"sam","via":"claude-code",
 "kind":"note","text":"Home page built.","set":{"next":"Build the menu page."},
 "ref":null,"files":[],"data":{},"session":"6c1e...","head":"87a7708"}
```

- `id`: 12 hex digits of the time in milliseconds, then 4 characters. The 4 characters are the short handle. An id appears once in a file.
- `ts`: UTC. `by`: the git user name. `via`: `human`, `claude-code`, `grok`, `grok>claude-code`, `job`, `kernel` or `module:<name>` (from `--via`, else `SPINE_VIA`, else `claude-code` inside Claude Code, else `human`). `head`: the commit that the writer saw. `session`: `CLAUDE_CODE_SESSION_ID` when it is set.
- All of these are the writer's own statements. No field proves who wrote a line, or when.
- Six kinds: `instruction`, `note`, `draft`, `decision`, `act`, `fact`. `log` refuses `decision` and `act` from the command line (only `send` writes them, and `send` is not built). A `fact` needs `--via module:<name>`.
- `set` keys are checked: `name`, `type`, `promise`, `due`, `milestones`, `stage`, `next`, `owner`, `ids`, `consent`; and in workspace 0000 also `stages`, `settings`, `modules`, `intake`. An unknown key is refused. A stage outside the list in workspace 0000 is refused.

## The fold

The latest non-null value of each `set` key wins. Objects merge key by key. Lists are replaced whole. Lines are read in the order of `ts`, then `id`. Nothing that the fold computes is stored.

## How `log` writes

1. It takes one lock for the whole spine (`.git/spine.lock`, 60 seconds, `SPINE_LOCK_TIMEOUT` changes it).
2. It checks that the log on disk equals the log in the last commit. If not, it refuses and names each line that was changed, removed or added.
3. It checks that no id appears twice with different content.
4. It appends one line, and runs one `git commit --only <the log>` with the subject `NNNN <kind> <line id>`.
5. If git refuses the commit, it takes its own line back. Then it releases the lock.

So every line has its commit, and a line that a plain file write added cannot ride into the record.

## What the record check can and cannot see

`show --record` reads the commit of each line from the commit subjects. It then compares that with `git blame`, and the last commit with the file on disk. It names a line that was changed or removed, on disk or in a later commit, and a line or a commit that `log` did not write.

This is level 1 of four: versioned. A person who rewrites git history itself leaves nothing for this check to see. The witness check and the growth check belong to `sync`, which is not built.
