---- MODULE TokenBudget ----
\* Abstract model of modules/loop/tokens.py guard: the budget is checked
\* BEFORE a call, the wrap-up reserve keeps the last tokens aside and the
\* termination mode decides what happens once the budget is spent.
EXTENDS Naturals

CONSTANTS Cap, Reserve, Cost, Mode, MaxIntents

Spendable == Cap - Reserve

VARIABLES used, verdict, intents

vars == <<used, verdict, intents>>

Init == used = 0 /\ verdict = "continue" /\ intents = 0

\* The loop starts a new LLM intent: only while the budget allows.
StartIntent ==
    /\ verdict = "continue"
    /\ intents < MaxIntents
    /\ intents' = intents + 1
    /\ UNCHANGED <<used, verdict>>

\* One LLM call: the guard checked before it, the call itself spends.
LlmCall ==
    /\ verdict = "continue"
    /\ used < Spendable
    /\ used' = used + Cost
    /\ UNCHANGED <<verdict, intents>>

\* Recompute the verdict from the spend.
Guard ==
    /\ verdict' =
        IF used >= Spendable
        THEN IF Mode = "save_tokens" THEN "wrapup" ELSE "deterministic_only"
        ELSE "continue"
    /\ UNCHANGED <<used, intents>>

Next == StartIntent \/ LlmCall \/ Guard

Spec == Init /\ [][Next]_vars

\* --- Invariants -----------------------------------------------------------

\* The hard cap is never crossed.
HardCap == used <= Cap

\* The wrap-up starts with the reserve still available.
WrapupKeepsReserve == verdict = "wrapup" => used + Reserve <= Cap

====
