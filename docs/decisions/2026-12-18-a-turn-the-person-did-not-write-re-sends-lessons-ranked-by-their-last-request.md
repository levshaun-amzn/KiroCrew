# A turn the person did not write re-sends lessons ranked by their last request

Decided by: Bolin Chen (maintainer, @bolichen97)
Date: 2026-12-18

## Decision

When the first turn after a compaction is one the person did not write (a runner
continuation, a sub-agent report, a wake: every turn that already matches no skill), the
preferences and lessons it re-sends are ranked by the last request the person wrote in that
session, or by nothing when none is kept; a turn the person wrote ranks as before, and the
per-message read, the session-start query and the resume re-send keep the turn's own text.

## Why

- After a mid-turn compaction the runner's continuation ranked the re-send by its own words,
  so a lesson the request named, which session start carried, was gone on the long turns
  where nobody types a follow-up.
- The spec rule is that only the person's own words rank, and the same turn already gives
  skill triggers nothing for that reason.
- Ranking by the last request brings back 20 of 20 such findings on the lesson-budget bench's
  store, where ranking by nothing brings back 0 to 7; re-sending the last block is not
  possible on the default settings, which keep no copy of it.
- The request is kept in memory only, per session and bounded (256 sessions, the first 6,000
  characters of each), and is never put in a prompt. A new conversation's first turn starts it
  again, so a new conversation never ranks by the one before; a resume keeps it.

## Evidence

- https://github.com/kirodotdev/KiroCrew/issues/55296#issuecomment-7844228116 -- the
  maintainer decision.
- https://github.com/kirodotdev/KiroCrew/issues/55296 -- the issue and its measurements.
