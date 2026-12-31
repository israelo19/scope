# Design

`scope` turns a task and a repo into one reviewed change:

```
walk the repo -> rank by words -> shortlist -> confirm -> budget -> worker -> diff -> apply?
     local          local         Haiku 5.5   Haiku 5.5   local    Opus 5.6   local
```

Choosing the files is the hard part. The worker can't fix a file it never sees, and extra files
distract it.

## How files are selected

1. **Walk** ([repomap.py](src/scope/repomap.py)). `git ls-files` lists the files, so every ignore
   rule holds. Secrets, vendored code, lockfiles, binaries and files over 1 MB are left out.
2. **Outline** ([outline.py](src/scope/outline.py)). Each file becomes a few lines: function and
   class signatures for code, key names for config. String values are dropped.
3. **Rank** ([prefilter.py](src/scope/prefilter.py)). A BM25-style word score, where rare words
   count for more, with a boost for hits in file names and signatures. It splits `RateLimiter` and
   `rate_limit` into words and trims endings, so "pagination" finds `paginate`.
4. **Shortlist** ([selector.py](src/scope/selector.py)). The cheap model sees the whole repo as a
   map of at most 90K tokens, with the 40 best word matches in detail at the top. It names up to
   12 files. This step aims not to miss anything.
5. **Confirm**. The same model reads the code of those files and keeps only those that must change,
   or that the change depends on. It can also add files the code points to. This step aims for
   precision.
6. **Budget** ([context.py](src/scope/context.py)). Files load in ranked order up to `--budget`, and
   the lowest-ranked are dropped first. If the top file alone is too big, it is cut to the parts
   that match the task.

Every path a model names must match a file from the walk, so invented paths are dropped.

## How the change is made

The worker quotes the lines to replace instead of writing a diff, because models get diff line
numbers wrong. Each quote must match exactly one place in the file. `scope` then builds the diff
itself, so what you review is what gets written ([patch.py](src/scope/patch.py)).

The worker gets at most two follow-ups, to ask for a missing file or to repair a quote that did
not match. All files are staged before any is replaced, and nothing is written if a file changed
in the meantime.

## What came from the research

I read the source of each open-source tool below. Cursor is closed, so only its docs were used.

| Tool | How it finds files | Taken | Avoided |
|---|---|---|---|
| Aider | PageRank over symbols picks what the *map* shows; the model then names files | fitting a map to a token budget, search/replace edits | graph libraries |
| Codebuff | a cheap model picks 12 paths from a symbol tree (its current CLI no longer does) | a cheap picker before a strong worker | a fixed count, unchecked paths |
| Cline, OpenCode | no selection step; the strong model searches in a loop | strict matching of edits | the crawl itself |
| Cursor | a search index plus an "explore" agent | | needs an index |
| Repomix | none; you write the globs | leaving out secrets, saying what was skipped | packing everything |
| RouteLLM, LiteLLM, Not Diamond | none; they choose models, not files | | nothing to route with two fixed models |

**Why build fresh:** none of these turns a task into a small set of files in one step. What was
worth reusing is a few hundred lines, and wrapping a tool would add far more code than that.

**Changes from the first plan:**

- *Two selector calls, not one.* The second reads real code. It more than halves the tokens sent on
  and doubles precision, for about 3 seconds.
- *Search in process, not ripgrep.* The files are already in memory, rare words can be weighted, and
  there is nothing extra to install.
- *Regex outlines, not tree-sitter.* The language pack downloads grammars at run time. The selector
  only needs a rough idea of what a file defines, and then reads the code itself.

## How well it selects

Each task is the title of a real commit, run on the repo as it was just before. A task counts as
found only if **every** source file the commit changed was selected. Precision is strict: a useful
file that only had to be read counts as wrong.

| Task set | Tasks | Median repo | Top 5 word matches | After shortlist | After confirm | Precision | Files |
|---|---|---|---|---|---|---|---|
| Fresh: 6 repos never used for tuning | 45 | 5,539 files | 51% | 89% | **78%** | 55% | 2.2 |
| Tuning: recent commits | 72 | 1,565 files | 54% | 85% | **82%** | 64% | 2.2 |
| SWE-bench Lite | 30 | 1,540 files | 40% | 97% | **97%** | 55% | 2.1 |

Trust the first row most. SWE-bench issues are old and well known, so the model may remember them.
Selection took about 7 seconds and cost about $0.014 per task.

**The confirm step has a price.** On the fresh set it cut the tokens sent on from 59K to 23K and
raised precision from 22% to 55%, but in five tasks it dropped a file the shortlist had found. So
the worker also gets a one-line outline of every shortlisted file that was left out, and can ask
for it. On the ten fresh tasks with a missed file, it asked for a missing one in 6, against 4
without those outlines.

**Huge repos are the weak spot.** In the tuning set, everything was found in 54 of 60 tasks in
normal repos, but only 5 of 12 in a 15,000-file monorepo.

### Tried on the tuning set

| Change | Everything found | Precision | Verdict |
|---|---|---|---|
| Medium effort (two runs) | 60 and 59 of 72 | 51%, 53% | |
| High effort (two runs) | 59 and 60 of 72 | 70%, 64% | used: same files found, less noise |
| 250K-token map | 59 of 72 | 48% | 6x the cost, no gain |
| Outlines of neighbouring files in confirm | 59 of 72 | 45% | no gain |
| Sonnet 5.6 as selector | 61 of 72 | 65% | 20x the cost, a gain within noise |

Without the word matches, an earlier version found everything in 63% of 19 commit tasks instead of
89%, so the free local step earns its place.

## End-to-end check

[evals/run_synthetic.py](evals/run_synthetic.py) builds a 103-file repo with six planted bugs,
look-alike decoys and fake secrets. It runs the real API, then executes the changed code. In three
runs of the current selector settings:

- all 18 fixes worked, and no fake secret was sent
- 17 of 18 selections held only relevant files; the other added one route that calls the fixed code
- each task took 5 to 12 seconds and cost $0.01 to $0.02

In real repos the worker reads more. One Flask fix took 17 seconds and cost $0.16, and the ten hard
tasks above cost $0.17 to $0.96 each.

## Known gaps

- Nothing runs the project's tests, so a change can apply cleanly and still be wrong.
- The benchmark scripts for real repos are not in this repo yet. Only the synthetic check is.
- Prices are a table in [llm.py](src/scope/llm.py) and need updating by hand.
