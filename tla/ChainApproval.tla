---- MODULE ChainApproval ----
\* Abstract model of modules/chain_approval.py: one pending record per
\* confirm step, operator decide, deadline expiry and failure-closed errors.
EXTENDS Naturals, FiniteSets

CONSTANTS Requests, Window, MaxTime, FailureClosed, StrictConsumer

VARIABLES phase, now, deadline, ran, ranLate, consented

vars == <<phase, now, deadline, ran, ranLate, consented>>

Init ==
    /\ phase = [i \in Requests |-> "new"]
    /\ now = 0
    /\ deadline = [i \in Requests |-> 0]
    /\ ran = {}
    /\ ranLate = {}
    /\ consented = {}

Create(i) ==
    /\ phase[i] = "new"
    /\ phase' = [phase EXCEPT ![i] = "pending"]
    /\ deadline' = [deadline EXCEPT ![i] = now + Window]
    /\ UNCHANGED <<now, ran, ranLate, consented>>

Tick ==
    /\ now < MaxTime
    /\ now' = now + 1
    /\ UNCHANGED <<phase, deadline, ran, ranLate, consented>>

\* decide() records a verdict with no deadline check of its own.
Approve(i) ==
    /\ phase[i] = "pending"
    /\ phase' = [phase EXCEPT ![i] = "approved"]
    /\ consented' = consented \cup {i}
    /\ UNCHANGED <<now, deadline, ran, ranLate>>

Deny(i) ==
    /\ phase[i] = "pending"
    /\ phase' = [phase EXCEPT ![i] = "denied"]
    /\ UNCHANGED <<now, deadline, ran, ranLate, consented>>

Expire(i) ==
    /\ phase[i] = "pending"
    /\ now >= deadline[i]
    /\ phase' = [phase EXCEPT ![i] = "expired"]
    /\ UNCHANGED <<now, deadline, ran, ranLate, consented>>

\* A store error during the decision: failure-closed denies, failure-open
\* approves without any operator consent.
StoreError(i) ==
    /\ phase[i] = "pending"
    /\ phase' = [phase EXCEPT ![i] = IF FailureClosed THEN "denied" ELSE "approved"]
    /\ UNCHANGED <<now, deadline, ran, ranLate, consented>>

\* The approver loop runs a step only while the window is open.
RunFromApprover(i) ==
    /\ phase[i] = "approved"
    /\ now < deadline[i]
    /\ ran' = ran \cup {i}
    /\ UNCHANGED <<phase, now, deadline, ranLate, consented>>

\* A reader that only checks status = approved runs a late approval.
RunFromReader(i) ==
    /\ ~StrictConsumer
    /\ phase[i] = "approved"
    /\ now >= deadline[i]
    /\ ran' = ran \cup {i}
    /\ ranLate' = ranLate \cup {i}
    /\ UNCHANGED <<phase, now, deadline, consented>>

Next == \/ \E i \in Requests :
              Create(i) \/ Approve(i) \/ Deny(i) \/ Expire(i) \/ StoreError(i)
              \/ RunFromApprover(i) \/ RunFromReader(i)
        \/ Tick
        \/ UNCHANGED vars

Spec == Init /\ [][Next]_vars

\* --- Invariants -----------------------------------------------------------

\* A step runs only with an operator approval behind it.
RunNeedsConsent == ran \subseteq consented

\* No run happens after the approval window closed.
NoLateRun == ranLate = {}

====
