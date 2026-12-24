---- MODULE LoopLifecycle ----
\* Abstract model of the autonomous loop: planner intents, worker claims
\* (leases), settlement, the task FSM and the round/token budget.
EXTENDS Naturals, FiniteSets

CONSTANTS Intents, MaxRounds, MaxInPlay, LeasesOK, Cells, FrontierGate

VARIABLES status, pending, inPlay, settled, leases, rounds, covered

vars == <<status, pending, inPlay, settled, leases, rounds, covered>>

Active == {"queued", "running", "paused"}
Terminal == {"done", "failed", "timeout", "exhausted", "handoff"}

Init ==
    /\ status = "queued"
    /\ pending = {}
    /\ inPlay = {}
    /\ settled = {}
    /\ leases = [i \in Intents |-> 0]
    /\ rounds = 0
    /\ covered = {}

\* The planner queues an intent (idempotent: only once per intent).
Plan(i) ==
    /\ i \in Intents
    /\ i \notin pending
    /\ i \notin inPlay
    /\ i \notin settled
    /\ status \in Active
    /\ pending' = pending \cup {i}
    /\ UNCHANGED <<status, inPlay, settled, leases, rounds, covered>>

\* A worker claims a pending intent. LeasesOK gates the lease guard so the
\* no-lease configuration exposes the double-claim bug; a settled intent is
\* never claimable again.
Claim(i) ==
    /\ i \in pending
    /\ i \notin settled
    /\ rounds < MaxRounds
    /\ Cardinality(inPlay) < MaxInPlay
    /\ (LeasesOK => leases[i] = 0)
    /\ pending' = pending \ {i}
    /\ inPlay' = inPlay \cup {i}
    /\ leases' = [leases EXCEPT ![i] = @ + 1]
    /\ rounds' = rounds + 1
    /\ UNCHANGED <<status, settled, covered>>

\* Retained delivery: the command is redelivered while still in play,
\* without releasing the lease.
Redeliver(i) ==
    /\ i \in inPlay
    /\ pending' = pending \cup {i}
    /\ UNCHANGED <<status, inPlay, settled, leases, rounds, covered>>

\* The worker reports: the intent settles and its lease is released.
Settle(i) ==
    /\ i \in inPlay
    /\ inPlay' = inPlay \ {i}
    /\ pending' = pending \ {i}
    /\ settled' = settled \cup {i}
    /\ leases' = [leases EXCEPT ![i] = @ - 1]
    /\ UNCHANGED <<status, rounds, covered>>

\* Coverage frontier progress: record_coverage closes one open cell.
Cover(c) ==
    /\ status \in Active
    /\ c \in Cells \ covered
    /\ covered' = covered \cup {c}
    /\ UNCHANGED <<status, pending, inPlay, settled, leases, rounds>>

FinishReady == covered = Cells \/ rounds >= MaxRounds

\* Task FSM: active -> active, active -> terminal, terminal -> running.
Pause ==
    /\ status = "running"
    /\ status' = "paused"
    /\ UNCHANGED <<pending, inPlay, settled, leases, rounds, covered>>

Resume ==
    /\ status = "paused"
    /\ status' = "running"
    /\ UNCHANGED <<pending, inPlay, settled, leases, rounds, covered>>

Finish(verdict) ==
    /\ status \in Active
    /\ verdict \in Terminal
    /\ (verdict # "done" \/ ~FrontierGate \/ FinishReady)
    /\ status' = verdict
    /\ UNCHANGED <<pending, inPlay, settled, leases, rounds, covered>>

Revive ==
    /\ status \in Terminal
    /\ status' = "running"
    /\ UNCHANGED <<pending, inPlay, settled, leases, rounds, covered>>

Next == \/ \E i \in Intents : Plan(i) \/ Claim(i) \/ Redeliver(i) \/ Settle(i)
        \/ \E c \in Cells : Cover(c)
        \/ Pause \/ Resume \/ Revive
        \/ \E v \in Terminal : Finish(v)

Fairness ==
    /\ \A c \in Cells : SF_vars(Cover(c))
    /\ \A i \in Intents : SF_vars(Plan(i)) /\ SF_vars(Claim(i)) /\ SF_vars(Settle(i))
    /\ SF_vars(Finish("done"))
    /\ SF_vars(Revive)

Spec == Init /\ [][Next]_vars /\ Fairness

\* --- Invariants -----------------------------------------------------------

\* One claim per intent at most.
NoDoubleClaim == \A i \in Intents : leases[i] <= 1

\* A lease exists exactly while the intent is in play.
LeaseMatchesInPlay == \A i \in Intents : (leases[i] = 1) <=> (i \in inPlay)

\* A settled intent is never pending or in play again.
SettledIsFinal ==
    /\ settled \cap pending = {}
    /\ settled \cap inPlay = {}

\* The round budget is never exceeded.
RoundsBounded == rounds <= MaxRounds

\* The status is always in the FSM vocabulary.
StatusKnown == status \in Active \cup Terminal

\* Normal termination requires a closed frontier or the round budget.
DoneNeedsClosureOrBudget == status = "done" => FinishReady

EventuallyReady == <> FinishReady

Termination == ([]<> FinishReady) => (<> (status = "done"))

====
