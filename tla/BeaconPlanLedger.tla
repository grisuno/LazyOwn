---- MODULE BeaconPlanLedger ----
\* Beacon loop plan ledger + queue-file recovery. A crash can occur after
\* the command is written to cmd_<id>.json but before the plan ledger is
\* persisted; restart then replays the same planned command. Queue dedupe
\* makes replay idempotent. Dedupe = FALSE models the pre-fix behavior.
\* Extended with concurrent writers, partial-write crashes and queue drains.
EXTENDS Naturals, FiniteSets

CONSTANTS Commands, Dedupe, Writers

VARIABLES counts, ledger, queue, crashed, drained, writes

vars == <<counts, ledger, queue, crashed, drained, writes>>

Init ==
    /\ counts = [c \in Commands |-> 0]
    /\ ledger = {}
    /\ queue = {}
    /\ crashed = FALSE
    /\ drained = {}
    /\ writes = [w \in Writers |-> 0]

\* One accepted append under Dedupe semantics (counts total accepted writes).
AppendCount(cmd) ==
    IF Dedupe
    THEN counts' = IF counts[cmd] > 0 THEN counts ELSE [counts EXCEPT ![cmd] = 1]
    ELSE counts' = [counts EXCEPT ![cmd] = counts[cmd] + 1]

\* Normal enqueue: queue write + plan ledger persist both succeed.
Enqueue(w, cmd) ==
    /\ w \in Writers
    /\ cmd \in Commands
    /\ writes[w] < 3
    /\ AppendCount(cmd)
    /\ ledger' = ledger \cup {cmd}
    /\ queue' = queue \cup {cmd}
    /\ writes' = [writes EXCEPT ![w] = writes[w] + 1]
    /\ UNCHANGED <<crashed, drained>>

\* Concurrent writer path: two workers append the same command; dedupe is
\* the only thing that keeps the queue count at one.
ConcurrentWrite(w1, w2, cmd) ==
    /\ w1 \in Writers /\ w2 \in Writers /\ w1 # w2
    /\ cmd \in Commands
    /\ writes[w1] < 3 /\ writes[w2] < 3
    /\ AppendCount(cmd)
    /\ ledger' = ledger \cup {cmd}
    /\ queue' = queue \cup {cmd}
    /\ writes' = [writes EXCEPT ![w1] = writes[w1] + 1, ![w2] = writes[w2] + 1]
    /\ UNCHANGED <<crashed, drained>>

\* Queue write succeeds, then the process dies before saving the ledger.
QueueThenCrash(w, cmd) ==
    /\ w \in Writers
    /\ cmd \in Commands
    /\ writes[w] < 3
    /\ AppendCount(cmd)
    /\ queue' = queue \cup {cmd}
    /\ writes' = [writes EXCEPT ![w] = writes[w] + 1]
    /\ UNCHANGED <<ledger, crashed, drained>>
    /\ crashed' = TRUE

\* Partial write: the queue file is torn/incomplete and the process dies;
\* recovery must rebuild from the ledger without duplicating the command.
PartialWrite(w, cmd) ==
    /\ w \in Writers
    /\ cmd \in Commands
    /\ writes[w] < 3
    /\ UNCHANGED <<counts, ledger, queue, drained>>
    /\ writes' = [writes EXCEPT ![w] = writes[w] + 1]
    /\ crashed' = TRUE

Recover(cmd) ==
    /\ crashed
    /\ cmd \in Commands
    /\ AppendCount(cmd)
    /\ ledger' = ledger \cup {cmd}
    /\ queue' = queue \cup {cmd}
    /\ crashed' = FALSE
    /\ UNCHANGED <<drained, writes>>

\* The beacon drains one queued command after reporting it.
Drain(cmd) ==
    /\ ~crashed
    /\ cmd \in queue
    /\ queue' = queue \ {cmd}
    /\ drained' = drained \cup {cmd}
    /\ UNCHANGED <<counts, ledger, crashed, writes>>

Next ==
    \/ \E w \in Writers, cmd \in Commands:
         Enqueue(w, cmd) \/ QueueThenCrash(w, cmd) \/ PartialWrite(w, cmd)
    \/ \E w1 \in Writers, w2 \in Writers, cmd \in Commands:
         ConcurrentWrite(w1, w2, cmd)
    \/ \E cmd \in Commands: Recover(cmd) \/ Drain(cmd)
    \/ UNCHANGED vars

Spec == Init /\ [][Next]_vars

\* --- Invariants -----------------------------------------------------------

NoDuplicateQueued == \A c \in Commands: counts[c] <= 1

LedgerSubsetQueue == \A c \in Commands: (c \in ledger) => counts[c] > 0

DrainedSubsetQueue == \A c \in Commands: (c \in drained) => counts[c] > 0

====
