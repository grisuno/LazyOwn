---- MODULE BlackObsidianC2 ----
\* LazyBeacon/2 convergence model for the BlackObsidianC2 Go/PocketBase C2.
\* Hybrid-PQ handshake creates an opaque session id; client binding prevents
\* cross-client reuse; monotonic counters and a replay window protect frames;
\* legacy AES-CFB frames are always rejected. CheckBinding = FALSE models the
\* missing-binding downgrade as a witness.
EXTENDS Naturals, FiniteSets

CONSTANTS Clients, Sessions, MaxCounter, CheckBinding, CheckLegacy, CheckReplay

VARIABLES sessionState, clientOf, firstClient, outCounter, inCounter, seen, replayed, legacyAccepted

vars == <<sessionState, clientOf, firstClient, outCounter, inCounter, seen, replayed, legacyAccepted>>

Init ==
    /\ sessionState = [s \in Sessions |-> "none"]
    /\ clientOf = [s \in Sessions |-> "none"]
    /\ firstClient = [s \in Sessions |-> "none"]
    /\ outCounter = [s \in Sessions |-> 0]
    /\ inCounter = [s \in Sessions |-> 0]
    /\ seen = [s \in Sessions |-> {}]
    /\ replayed = [s \in Sessions |-> FALSE]
    /\ legacyAccepted = FALSE

Handshake(s) ==
    /\ s \in Sessions
    /\ sessionState[s] = "none"
    /\ sessionState' = [sessionState EXCEPT ![s] = "open"]
    /\ clientOf' = [clientOf EXCEPT ![s] = "none"]
    /\ firstClient' = [firstClient EXCEPT ![s] = "none"]
    /\ outCounter' = [outCounter EXCEPT ![s] = 0]
    /\ inCounter' = [inCounter EXCEPT ![s] = 0]
    /\ seen' = [seen EXCEPT ![s] = {}]
    /\ replayed' = [replayed EXCEPT ![s] = FALSE]
    /\ UNCHANGED legacyAccepted

Bind(s, c) ==
    /\ s \in Sessions
    /\ c \in Clients
    /\ sessionState[s] \in {"open", "bound"}
    /\ \/ clientOf[s] = "none"
       \/ clientOf[s] = c
       \/ ~CheckBinding
    /\ sessionState' = [sessionState EXCEPT ![s] = "bound"]
    /\ clientOf' = [clientOf EXCEPT ![s] = c]
    /\ firstClient' = [firstClient EXCEPT ![s] = IF firstClient[s] = "none" THEN c ELSE firstClient[s]]
    /\ UNCHANGED <<outCounter, inCounter, seen, replayed, legacyAccepted>>

Poll(s, c) ==
    /\ s \in Sessions
    /\ c \in Clients
    /\ sessionState[s] = "bound"
    /\ clientOf[s] = c
    /\ outCounter[s] < MaxCounter
    /\ outCounter' = [outCounter EXCEPT ![s] = @ + 1]
    /\ UNCHANGED <<sessionState, clientOf, firstClient, inCounter, seen, replayed, legacyAccepted>>

Report(s, c, n) ==
    /\ s \in Sessions
    /\ c \in Clients
    /\ sessionState[s] = "bound"
    /\ clientOf[s] = c
    /\ n > inCounter[s]
    /\ n <= MaxCounter
    /\ inCounter' = [inCounter EXCEPT ![s] = n]
    /\ seen' = [seen EXCEPT ![s] = @ \cup {n}]
    /\ UNCHANGED <<sessionState, clientOf, firstClient, outCounter, replayed, legacyAccepted>>

Replay(s, c, n) ==
    /\ s \in Sessions
    /\ c \in Clients
    /\ sessionState[s] = "bound"
    /\ clientOf[s] = c
    /\ n \in seen[s]
    /\ IF CheckReplay
       THEN UNCHANGED vars
       ELSE /\ replayed' = [replayed EXCEPT ![s] = TRUE]
            /\ UNCHANGED <<sessionState, clientOf, firstClient, outCounter, inCounter, seen, legacyAccepted>>

Expire(s) ==
    /\ s \in Sessions
    /\ sessionState[s] \in {"open", "bound"}
    /\ sessionState' = [sessionState EXCEPT ![s] = "expired"]
    /\ UNCHANGED <<clientOf, firstClient, outCounter, inCounter, seen, replayed, legacyAccepted>>

LegacyFrame(c) ==
    /\ c \in Clients
    /\ IF CheckLegacy
       THEN UNCHANGED vars
       ELSE /\ legacyAccepted' = TRUE
            /\ UNCHANGED <<sessionState, clientOf, firstClient, outCounter, inCounter, seen, replayed>>

Next ==
    \/ \E s \in Sessions: Handshake(s) \/ Expire(s)
    \/ \E s \in Sessions, c \in Clients: Bind(s, c) \/ Poll(s, c)
    \/ \E s \in Sessions, c \in Clients, n \in 1..MaxCounter: Report(s, c, n) \/ Replay(s, c, n)
    \/ \E c \in Clients: LegacyFrame(c)
    \/ UNCHANGED vars

Spec == Init /\ [][Next]_vars

\* --- Invariants -----------------------------------------------------------

NoReplayAccepted == \A s \in Sessions: replayed[s] = FALSE

NoLegacyAccepted == legacyAccepted = FALSE

CountersBounded == \A s \in Sessions: outCounter[s] <= MaxCounter /\ inCounter[s] <= MaxCounter

NoFrameBeforeHandshake ==
    \A s \in Sessions:
        (outCounter[s] > 0 \/ inCounter[s] > 0) => sessionState[s] \in {"bound", "expired"}

NoSessionRebind ==
    \A s \in Sessions: clientOf[s] = "none" \/ clientOf[s] = firstClient[s]

====
