---- MODULE BeaconLifecycle ----
\* Beacon tasking protocol as implemented today by
\* lazyc2/beacons/service.py: commands sit in a per-client queue
\* (deduplicated against pending entries), a poll pops the head and
\* encrypts it to the beacon, and nothing acknowledges the delivery.
\*
\* The model asks the question the noisy integration tests cannot answer
\* exhaustively: can a queued command be lost? TLC answers with a concrete
\* counterexample trace when it can.
EXTENDS Naturals, Sequences, TLC

CONSTANTS Clients, Commands

VARIABLES
    queue,      \* c \in Clients |-> Seq(Commands): waiting, not yet delivered
    inbox,      \* c \in Clients |-> SUBSET Commands: delivered, not yet run
    executed    \* c \in Clients |-> Seq(Commands): reported results, in order

vars == <<queue, inbox, executed>>

TypeOK ==
    /\ queue \in [Clients -> Seq(Commands)]
    /\ inbox \in [Clients -> SUBSET Commands]
    /\ executed \in [Clients -> Seq(Commands)]

Init ==
    /\ queue = [c \in Clients |-> <<>>]
    /\ inbox = [c \in Clients |-> {}]
    /\ executed = [c \in Clients |-> <<>>]

\* The operator enqueues one command; the real _queue_commands skips
\* entries already pending (file lock, then append-if-absent).
Queue(c, cmd) ==
    /\ \A i \in 1..Len(queue[c]): queue[c][i] # cmd
    /\ queue' = [queue EXCEPT ![c] = Append(@, cmd)]
    /\ UNCHANGED <<inbox, executed>>

\* A poll pops the head and hands it to the beacon: the queue no longer
\* holds it, so a crash before execution loses it.
Poll(c) ==
    /\ Len(queue[c]) > 0
    /\ inbox' = [inbox EXCEPT ![c] = @ \cup {Head(queue[c])}]
    /\ queue' = [queue EXCEPT ![c] = Tail(@)]
    /\ UNCHANGED executed

\* The beacon runs a delivered command and reports the result.
Execute(c, cmd) ==
    /\ cmd \in inbox[c]
    /\ inbox' = [inbox EXCEPT ![c] = @ \ {cmd}]
    /\ executed' = [executed EXCEPT ![c] = Append(@, cmd)]
    /\ UNCHANGED queue

\* The beacon process dies: whatever was delivered but not run is gone,
\* while the file-backed queue survives.
Crash(c) ==
    /\ inbox' = [inbox EXCEPT ![c] = {}]
    /\ UNCHANGED <<queue, executed>>

Next ==
    \E c \in Clients, cmd \in Commands:
        \/ Queue(c, cmd)
        \/ Poll(c)
        \/ Execute(c, cmd)
        \/ Crash(c)

\* Delivery and execution are weakly fair; crashes are not: a crash may
\* happen exactly once, at the worst moment, which is what reality allows.
Fairness == \A c \in Clients: WF_vars(Poll(c)) /\ WF_vars(\E cmd \in Commands: Execute(c, cmd))

\* State predicates used by the liveness property.
Pending(c, cmd) ==
    \/ cmd \in inbox[c]
    \/ \E i \in 1..Len(queue[c]): queue[c][i] = cmd

Ran(c, cmd) == \E i \in 1..Len(executed[c]): executed[c][i] = cmd

\* Every command that becomes pending is eventually executed.
\* Expected to be VIOLATED by this spec: the counterexample is the loss
\* window between Poll and Execute.
NoLoss ==
    \A c \in Clients, cmd \in Commands:
        (Pending(c, cmd)) ~> (Ran(c, cmd))

\* No command is executed twice (a re-queue after execution is allowed by
\* the dedupe, which only looks at pending entries).
NoDoubleExecution ==
    \A c \in Clients, cmd \in Commands:
        Len(SelectSeq(executed[c], LAMBDA x: x = cmd)) <= 1

====
