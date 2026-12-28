# Proposal: keep finished files when a build is started again

Status: for the CEO's review. Nothing is built. Written by Claude, 28 December 2026.

## What happens now

Within one build, a finished file is kept while its instructions stay the same. A new
build of the same milestone starts from nothing: every file is written again, also the
ones that were finished and whose instructions did not change.

Testchat, remembering web pages, 28 December: three failed builds (51, 52 and 53) had finished 11
files between them, all thrown away. The time is small, about a minute a build. The
cost is luck: each file Qwen writes again can come out wrong. In build 53 the page store took four
tries, though builds 51 and 52 had each finished it.

## What would change

A new build takes a finished file over from the last failed build only when all of this holds:

1. The local coder wrote it, and the record shows it.
2. Its instructions, agreed data, tests and the live version it started from are the same, byte for byte.
3. Every file it depends on was taken over too.
4. Its own tests pass again in the new build. The full test run at the end stays as it is.

Otherwise the file is written again. The report names each file taken over and the build it came from.

## Risks

- A file that passed its tests but has a hidden fault stays, where a rewrite might have lost it.
- Corrected tests must always count as a change, or a fault slips through. Point 2 covers that.
- A build that finished on its third start is no proof that Qwen can do the whole milestone in one go. The
  report must say so.

## Recommendation

Wait for one more milestone. The repairs D-330 to D-332 remove the causes of several of these
restarts. If the next milestone still needs a second start with unchanged finished files, build this.
