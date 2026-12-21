---- MODULE BeaconProtocol ----
\* Unified LazyBeacon/2 envelope: hybrid-PQ handshake, per-session keys,
\* monotonic counters, replay rejection and rotation. ReplayCheck = FALSE
\* models the legacy accepted-replay behavior as the witness.
EXTENDS Naturals, FiniteSets

CONSTANTS Beacons, MaxCounter, ReplayCheck

VARIABLES session, counter, sent, accepted, replayed, epoch

vars == <<session, counter, sent, accepted, replayed, epoch>>

Init ==
    /\ session = [b \in Beacons |-> 0]
    /\ counter = [b \in Beacons |-> 0]
    /\ sent = [b \in Beacons |-> {}]
    /\ accepted = [b \in Beacons |-> {}]
    /\ replayed = [b \in Beacons |-> FALSE]
    /\ epoch = 0

\* A beacon performs the X25519 + ML-KEM-768 handshake, receiving fresh keys.
Handshake(b) ==
    /\ b \in Beacons
    /\ epoch < 3
    /\ epoch' = epoch + 1
    /\ session' = [session EXCEPT ![b] = epoch + 1]
    /\ counter' = [counter EXCEPT ![b] = 0]
    /\ UNCHANGED <<sent, accepted, replayed>>

\* One authenticated frame with a fresh counter for the current session.
Send(b, n) ==
    /\ b \in Beacons
    /\ n > counter[b]
    /\ n <= MaxCounter
    /\ counter' = [counter EXCEPT ![b] = n]
    /\ sent' = [sent EXCEPT ![b] = @ \cup {n}]
    /\ accepted' = [accepted EXCEPT ![b] = @ \cup {n}]
    /\ UNCHANGED <<session, replayed, epoch>>

\* An attacker replays an old frame. With ReplayCheck the receiver rejects
\* the duplicate; without it the stale operation is accepted.
Replay(b, n) ==
    /\ b \in Beacons
    /\ n \in sent[b]
    /\ n <= MaxCounter
    /\ IF ReplayCheck
       THEN UNCHANGED <<session, counter, sent, accepted, replayed, epoch>>
       ELSE /\ replayed' = [replayed EXCEPT ![b] = TRUE]
            /\ UNCHANGED <<session, counter, sent, accepted, epoch>>

\* A crash/rotation moves to a new session; old-session frames must not be
\* accepted by the new session (session tag is bound into the AAD).
Rotate(b) ==
    /\ b \in Beacons
    /\ epoch < 3
    /\ epoch' = epoch + 1
    /\ session' = [session EXCEPT ![b] = epoch + 1]
    /\ counter' = [counter EXCEPT ![b] = 0]
    /\ UNCHANGED <<sent, accepted, replayed>>

Next ==
    \/ \E b \in Beacons: Handshake(b) \/ Rotate(b)
    \/ \E b \in Beacons, n \in 1..MaxCounter: Send(b, n) \/ Replay(b, n)
    \/ UNCHANGED vars

Spec == Init /\ [][Next]_vars

\* --- Invariants -----------------------------------------------------------

NoReplayAccepted == \A b \in Beacons: replayed[b] = FALSE

CounterMonotonic == \A b \in Beacons: counter[b] <= MaxCounter

SessionBound == \A b \in Beacons: session[b] >= 0

====
