---- MODULE LeaseFencing ----
\* LeaseStore fencing tokens with persistent token counter, including the
\* release and sweep paths that delete lease rows. A deleted row must never
\* reset the token: otherwise a stale worker could match a fresh claim.
\* Fencing = FALSE models the old tokenless store and exposes the stale race.
EXTENDS Naturals, FiniteSets

CONSTANTS Workers, MaxClaims, Fencing

VARIABLES owner, token, held, active, staleOps

vars == <<owner, token, held, active, staleOps>>

Init ==
    /\ owner = "none"
    /\ token = 0
    /\ held = [w \in Workers |-> 0]
    /\ active = FALSE
    /\ staleOps = {}

\* A worker takes the lease when free or after expiry/release/sweep.
\* The token comes from the persistent counter and increases monotonically.
Claim(w) ==
    /\ w \in Workers
    /\ ~active
    /\ token < MaxClaims
    /\ token' = token + 1
    /\ owner' = w
    /\ held' = [held EXCEPT ![w] = token + 1]
    /\ active' = TRUE
    /\ UNCHANGED staleOps

Expire ==
    /\ active
    /\ active' = FALSE
    /\ UNCHANGED <<owner, token, held, staleOps>>

\* release() deletes the row without resetting the persistent counter.
Release(w) ==
    /\ active
    /\ owner = w
    /\ active' = FALSE
    /\ owner' = "none"
    /\ UNCHANGED <<token, held, staleOps>>

\* sweep() deletes an expired row; the counter is still monotonic.
Sweep ==
    /\ ~active
    /\ owner # "none"
    /\ owner' = "none"
    /\ UNCHANGED <<token, held, active, staleOps>>

\* A worker whose held token is not the current token attempts an operation.
\* With Fencing the operation is rejected and state is unchanged; without it
\* the stale owner records an illegal operation.
StaleOp(w) ==
    /\ w \in Workers
    /\ held[w] > 0
    /\ (owner # w \/ held[w] # token)
    /\ IF Fencing
       THEN UNCHANGED vars
       ELSE /\ staleOps' = staleOps \cup {w}
            /\ UNCHANGED <<owner, token, held, active>>

Next == \E w \in Workers: Claim(w) \/ StaleOp(w) \/ Release(w) \/ Expire \/ Sweep

Spec == Init /\ [][Next]_vars

\* --- Invariants -----------------------------------------------------------

OwnerHasCurrentToken ==
    active => (owner # "none" /\ owner \in Workers /\ held[owner] = token)

NoStaleOperations == staleOps = {}

====
