---- MODULE BeaconMutation ----
\* Uniform mutation gate for every beacon family: a candidate is promotable
\* only after static prefilter, live telemetry, mandatory canary, optional
\* ground truth and a full post-foothold beacon_loop observation.
EXTENDS Naturals, FiniteSets

CONSTANTS Families, Candidates, StrictGates

VARIABLES tested, canaryOk, telemetryOk, groundTruthOk, loopOk, promoted, verdict

vars == <<tested, canaryOk, telemetryOk, groundTruthOk, loopOk, promoted, verdict>>

Init ==
    /\ tested = {}
    /\ canaryOk = {}
    /\ telemetryOk = {}
    /\ groundTruthOk = {}
    /\ loopOk = {}
    /\ promoted = {}
    /\ verdict = [c \in Candidates |-> "pending"]

\* Run one candidate through the lab oracle.
Evaluate(f, c) ==
    /\ f \in Families
    /\ c \in Candidates
    /\ c \notin tested
    /\ tested' = tested \cup {c}
    /\ canaryOk' = canaryOk \cup {c}
    /\ telemetryOk' = telemetryOk \cup {c}
    /\ groundTruthOk' = groundTruthOk \cup {c}
    /\ loopOk' = loopOk \cup {c}
    /\ verdict' = [verdict EXCEPT ![c] = IF StrictGates THEN "clean" ELSE "absent"]
    /\ UNCHANGED <<promoted>>

\* Promote only a clean candidate after the complete itinerary.
Promote(c) ==
    /\ c \in tested
    /\ verdict[c] = "clean"
    /\ (StrictGates => (c \in canaryOk /\ c \in telemetryOk /\ c \in groundTruthOk /\ c \in loopOk))
    /\ promoted' = promoted \cup {c}
    /\ UNCHANGED <<tested, canaryOk, telemetryOk, groundTruthOk, loopOk, verdict>>

\* A sloppy operator can promote a non-clean candidate when gates are off.
LeakPromote(c) ==
    /\ c \in tested
    /\ c \notin promoted
    /\ ~StrictGates
    /\ promoted' = promoted \cup {c}
    /\ UNCHANGED <<tested, canaryOk, telemetryOk, groundTruthOk, loopOk, verdict>>

Next ==
    \/ \E f \in Families, c \in Candidates: Evaluate(f, c)
    \/ \E c \in Candidates: Promote(c) \/ LeakPromote(c)
    \/ UNCHANGED vars

Spec == Init /\ [][Next]_vars

PromotionRequiresOracle ==
    \A c \in promoted:
        StrictGates => (c \in canaryOk /\ c \in telemetryOk /\ c \in groundTruthOk /\ c \in loopOk)

OnlyCleanPromoted == \A c \in promoted: verdict[c] = "clean"

====
