---- MODULE BeaconPlanLedger ----
\* Beacon loop plan ledger + queue-file recovery. A crash can occur after
\* the command is written to cmd_<id>.json but before the plan ledger is
\* persisted; restart then replays the same planned command. Queue dedupe
\* makes replay idempotent. Dedupe = FALSE models the pre-fix behavior.
EXTENDS Naturals, FiniteSets

CONSTANTS Commands, Dedupe

VARIABLES counts, ledger, crashed

vars == <<counts, ledger, crashed>>

Init ==
    /\ counts = [c \in Commands |-> 0]
    /\ ledger = {}
    /\ crashed = FALSE

Enqueue(cmd) ==
    /\ cmd \in Commands
    /\ IF Dedupe
       THEN counts' = IF counts[cmd] > 0 THEN counts ELSE [counts EXCEPT ![cmd] = 1]
       ELSE counts' = [counts EXCEPT ![cmd] = counts[cmd] + 1]
    /\ ledger' = ledger \cup {cmd}
    /\ UNCHANGED crashed

\* Queue write succeeds, then the process dies before saving the ledger.
QueueThenCrash(cmd) ==
    /\ cmd \in Commands
    /\ IF Dedupe
       THEN counts' = IF counts[cmd] > 0 THEN counts ELSE [counts EXCEPT ![cmd] = 1]
       ELSE counts' = [counts EXCEPT ![cmd] = counts[cmd] + 1]
    /\ UNCHANGED ledger
    /\ crashed' = TRUE

Recover(cmd) ==
    /\ crashed
    /\ cmd \in Commands
    /\ IF Dedupe
       THEN counts' = IF counts[cmd] > 0 THEN counts ELSE [counts EXCEPT ![cmd] = 1]
       ELSE counts' = [counts EXCEPT ![cmd] = counts[cmd] + 1]
    /\ ledger' = ledger \cup {cmd}
    /\ crashed' = FALSE

Next == \E cmd \in Commands: Enqueue(cmd) \/ QueueThenCrash(cmd) \/ Recover(cmd)

Spec == Init /\ [][Next]_vars

\* --- Invariants -----------------------------------------------------------

NoDuplicateQueued == \A c \in Commands: counts[c] <= 1

LedgerSubsetQueue == \A c \in Commands: (c \in ledger) => counts[c] > 0

====
