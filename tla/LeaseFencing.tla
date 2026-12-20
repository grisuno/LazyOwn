---- MODULE LeaseFencing ----
\* LeaseStore fencing tokens: a reclaimed lease increments its token and
\* stale owners cannot heartbeat or settle the newer claim. Fencing = FALSE
\* models the old tokenless store and exposes the stale-owner race.
EXTENDS Naturals, FiniteSets

CONSTANTS Workers, MaxClaims, Fencing

VARIABLES owner, token, held, expired, staleOps

vars == <<owner, token, held, expired, staleOps>>

Init ==
    /\ owner = "none"
    /\ token = 0
    /\ held = [w \in Workers |-> 0]
    /\ expired = FALSE
    /\ staleOps = {}

\* A worker takes the lease when free or after expiry; the token increases.
Claim(w) ==
    /\ w \in Workers
    /\ owner # w
    /\ token < MaxClaims
    /\ (owner = "none" \/ expired)
    /\ token' = token + 1
    /\ owner' = w
    /\ held' = [held EXCEPT ![w] = token + 1]
    /\ expired' = FALSE
    /\ UNCHANGED staleOps

Expire ==
    /\ owner # "none"
    /\ ~expired
    /\ expired' = TRUE
    /\ UNCHANGED <<owner, token, held, staleOps>>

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
            /\ UNCHANGED <<owner, token, held, expired>>

Next == \E w \in Workers: Claim(w) \/ StaleOp(w) \/ Expire

Spec == Init /\ [][Next]_vars

\* --- Invariants -----------------------------------------------------------

OwnerHasCurrentToken == (owner # "none") => (held[owner] = token)

NoStaleOperations == staleOps = {}

====
