---- MODULE BeaconLifecycleAcked ----
\* Repaired beacon tasking: the queue keeps a command until the beacon
\* acknowledges its report (or the retry redelivers it), so a crash can
\* only cost a retry, never the command. Execution is deduplicated by
\* command id, which turns the retry into at-most-once execution.
EXTENDS Naturals, Sequences, TLC

CONSTANTS Clients, Commands, MaxCrashes, MaxExecuted, Dedupe
\* Dedupe: TRUE once the executor skips already-executed command ids;
\* FALSE matches the C2-only retention fix (at-least-once window).

VARIABLES
    queue,      \* c \in Clients |-> Seq(Commands): waiting for an ack
    inflight,   \* c \in Clients |-> SUBSET Commands: delivered, unacked
    executed,   \* c \in Clients |-> Seq(Commands): reported results
    crashes     \* Nat: how many beacon crashes happened so far

vars == <<queue, inflight, executed, crashes>>

TypeOK ==
    /\ queue \in [Clients -> Seq(Commands)]
    /\ inflight \in [Clients -> SUBSET Commands]
    /\ executed \in [Clients -> Seq(Commands)]
    /\ crashes \in 0..MaxCrashes

Init ==
    /\ queue = [c \in Clients |-> <<>>]
    /\ inflight = [c \in Clients |-> {}]
    /\ executed = [c \in Clients |-> <<>>]
    /\ crashes = 0

Queue(c, cmd) ==
    /\ \A i \in 1..Len(queue[c]): queue[c][i] # cmd
    /\ queue' = [queue EXCEPT ![c] = Append(@, cmd)]
    /\ UNCHANGED <<inflight, executed, crashes>>

\* Deliver (or redeliver) the head; it stays in the queue until acked.
Poll(c) ==
    /\ Len(queue[c]) > 0
    /\ inflight' = [inflight EXCEPT ![c] = @ \cup {Head(queue[c])}]
    /\ UNCHANGED <<queue, executed, crashes>>

\* Execute only what was never executed: the id is the dedupe key.
\* Without Dedupe the redelivery window can execute a command twice.
Execute(c, cmd) ==
    /\ cmd \in inflight[c]
    /\ Len(executed[c]) < MaxExecuted
    /\ (Dedupe => \A i \in 1..Len(executed[c]): executed[c][i] # cmd)
    /\ executed' = [executed EXCEPT ![c] = Append(@, cmd)]
    /\ UNCHANGED <<queue, inflight, crashes>>

\* The report acks the head once its result arrived.
Ack(c) ==
    /\ Len(queue[c]) > 0
    /\ Head(queue[c]) \in inflight[c]
    /\ \E i \in 1..Len(executed[c]): executed[c][i] = Head(queue[c])
    /\ queue' = [queue EXCEPT ![c] = Tail(@)]
    /\ inflight' = [inflight EXCEPT ![c] = @ \ {Head(queue[c])}]
    /\ UNCHANGED <<executed, crashes>>

\* Crashes are bounded: fairness cannot rule out a crash scheduled
\* forever, while a real beacon crashes finitely often.
Crash(c) ==
    /\ crashes < MaxCrashes
    /\ inflight' = [inflight EXCEPT ![c] = {}]
    /\ crashes' = crashes + 1
    /\ UNCHANGED <<queue, executed>>

Next ==
    \E c \in Clients, cmd \in Commands:
        \/ Queue(c, cmd)
        \/ Poll(c)
        \/ Execute(c, cmd)
        \/ Ack(c)
        \/ Crash(c)

Fairness ==
    \A c \in Clients:
        WF_vars(Poll(c)) /\ WF_vars(\E cmd \in Commands: Execute(c, cmd)) /\ WF_vars(Ack(c))

Pending(c, cmd) ==
    \/ cmd \in inflight[c]
    \/ \E i \in 1..Len(queue[c]): queue[c][i] = cmd

Ran(c, cmd) == \E i \in 1..Len(executed[c]): executed[c][i] = cmd

NoLoss ==
    \A c \in Clients, cmd \in Commands:
        (Pending(c, cmd)) ~> (Ran(c, cmd))

NoDoubleExecution ==
    \A c \in Clients, cmd \in Commands:
        Len(SelectSeq(executed[c], LAMBDA x: x = cmd)) <= 1

====
