---- MODULE PolicyResolution ----
\* Abstract model of modules/loop/intercept_rules.py resolution:
\* ordered ask/deny rules, ask-shadowed-by-deny, guard evaluation failure,
\* turbo/auto-approve fast paths, construction gate for argv allow rules
\* over code-running programs and lane-catalogue template overrides.
EXTENDS Naturals, FiniteSets

CONSTANTS Commands, RuleSlots, High, Low, Tokens,
          RespectShadow, GuardErrorIsHuman, ConstructionGate, CatalogueGate

Verdicts == {"allow", "ask", "deny"}
Kinds == {"regex", "argv_prefix"}

VARIABLES active, verdict, rule_kind, rule_code, matched,
          guard_error, turbo, auto, has_override, requested, supplied

vars == <<active, verdict, rule_kind, rule_code, matched,
          guard_error, turbo, auto, has_override, requested, supplied>>

Init ==
    /\ active = [r \in RuleSlots |-> FALSE]
    /\ verdict = [r \in RuleSlots |-> "allow"]
    /\ rule_kind = [r \in RuleSlots |-> "regex"]
    /\ rule_code = [r \in RuleSlots |-> FALSE]
    /\ matched = [c \in Commands |-> {}]
    /\ guard_error = [c \in Commands |-> FALSE]
    /\ turbo = FALSE
    /\ auto = [c \in Commands |-> FALSE]
    /\ has_override = FALSE
    /\ requested = {}
    /\ supplied = {}

ActiveMatched(activeF, matchedF, c) ==
    {r \in matchedF[c] : activeF[r]}

TopRule(activeF, matchedF, c) ==
    LET m == ActiveMatched(activeF, matchedF, c)
    IN IF m = {} THEN "none"
       ELSE IF High \in m THEN High
       ELSE Low

BaseVerdict(activeF, verdictF, matchedF, guardF, c) ==
    LET top == TopRule(activeF, matchedF, c)
    IN IF guardF[c] THEN "ask"
       ELSE IF top = "none" THEN "deny"
       ELSE verdictF[top]

AskShadowed(activeF, verdictF, matchedF, guardF, c) ==
    LET top == TopRule(activeF, matchedF, c)
        m == ActiveMatched(activeF, matchedF, c)
    IN /\ ~guardF[c]
       /\ top # "none"
       /\ verdictF[top] = "ask"
       /\ \E r \in m : r # top /\ verdictF[r] = "deny"

HumanOnly(activeF, verdictF, matchedF, guardF, c) ==
    (guardF[c] /\ GuardErrorIsHuman)
    \/ (~guardF[c] /\ AskShadowed(activeF, verdictF, matchedF, guardF, c) /\ RespectShadow)

EffectiveOf(activeF, verdictF, matchedF, guardF, turboVal, autoF, c) ==
    LET base == BaseVerdict(activeF, verdictF, matchedF, guardF, c)
        human == HumanOnly(activeF, verdictF, matchedF, guardF, c)
    IN IF base = "ask" /\ ~human /\ (turboVal \/ autoF[c]) THEN "allow" ELSE base

Effective(c) ==
    EffectiveOf(active, verdict, matched, guard_error, turbo, auto, c)

AddedDenyEffective(c) ==
    LET active2 == [active EXCEPT ![Low] = TRUE]
        verdict2 == [verdict EXCEPT ![Low] = "deny"]
        matched2 == [matched EXCEPT ![c] = matched[c] \cup {Low}]
    IN EffectiveOf(active2, verdict2, matched2, guard_error, turbo, auto, c)

Rank(v) ==
    CASE v = "deny" -> 0
      [] v = "ask" -> 1
      [] v = "allow" -> 2

AddRule(r, k, v, cr) ==
    /\ ~(ConstructionGate /\ k = "argv_prefix" /\ v = "allow" /\ cr)
    /\ active' = [active EXCEPT ![r] = TRUE]
    /\ rule_kind' = [rule_kind EXCEPT ![r] = k]
    /\ verdict' = [verdict EXCEPT ![r] = v]
    /\ rule_code' = [rule_code EXCEPT ![r] = cr]
    /\ UNCHANGED <<matched, guard_error, turbo, auto, has_override, requested, supplied>>

RemoveRule(r) ==
    /\ active' = [active EXCEPT ![r] = FALSE]
    /\ UNCHANGED <<verdict, rule_kind, rule_code, matched,
                   guard_error, turbo, auto, has_override, requested, supplied>>

SetMatched(c, s) ==
    /\ matched' = [matched EXCEPT ![c] = s]
    /\ UNCHANGED <<active, verdict, rule_kind, rule_code,
                   guard_error, turbo, auto, has_override, requested, supplied>>

SetGuardError(c, b) ==
    /\ guard_error' = [guard_error EXCEPT ![c] = b]
    /\ UNCHANGED <<active, verdict, rule_kind, rule_code, matched,
                   turbo, auto, has_override, requested, supplied>>

SetTurbo(b) ==
    /\ turbo' = b
    /\ UNCHANGED <<active, verdict, rule_kind, rule_code, matched,
                   guard_error, auto, has_override, requested, supplied>>

SetAuto(c, b) ==
    /\ auto' = [auto EXCEPT ![c] = b]
    /\ UNCHANGED <<active, verdict, rule_kind, rule_code, matched,
                   guard_error, turbo, has_override, requested, supplied>>

SetOverride(b) ==
    /\ has_override' = b
    /\ UNCHANGED <<active, verdict, rule_kind, rule_code, matched,
                   guard_error, turbo, auto, requested, supplied>>

SetRequested(s) ==
    /\ requested' = s
    /\ UNCHANGED <<active, verdict, rule_kind, rule_code, matched,
                   guard_error, turbo, auto, has_override, supplied>>

SetSupplied(s) ==
    /\ supplied' = s
    /\ UNCHANGED <<active, verdict, rule_kind, rule_code, matched,
                   guard_error, turbo, auto, has_override, requested>>

Next ==
    \/ \E r \in RuleSlots :
         RemoveRule(r)
    \/ \E r \in RuleSlots, k \in Kinds, v \in Verdicts, cr \in BOOLEAN :
         AddRule(r, k, v, cr)
    \/ \E c \in Commands, s \in SUBSET RuleSlots :
         SetMatched(c, s)
    \/ \E c \in Commands, b \in BOOLEAN :
         SetGuardError(c, b)
    \/ \E b \in BOOLEAN :
         SetTurbo(b)
    \/ \E c \in Commands, b \in BOOLEAN :
         SetAuto(c, b)
    \/ \E b \in BOOLEAN :
         SetOverride(b)
    \/ \E s \in SUBSET Tokens :
         SetRequested(s)
    \/ \E s \in SUBSET Tokens :
         SetSupplied(s)

Spec == Init /\ [][Next]_vars

ResolvedWith(supply) ==
    IF ~has_override THEN "code"
    ELSE IF requested \subseteq supply THEN "override"
    ELSE IF CatalogueGate THEN "code" ELSE "literal"

ResolvedCatalogue == ResolvedWith(supplied)

\* --- Invariants -----------------------------------------------------------

NoRejectedRule ==
    \A r \in RuleSlots :
        active[r] => ~(rule_kind[r] = "argv_prefix" /\ verdict[r] = "allow" /\ rule_code[r])

TurboNeverGrantsDenied ==
    \A c \in Commands :
        (BaseVerdict(active, verdict, matched, guard_error, c) = "deny"
         \/ AskShadowed(active, verdict, matched, guard_error, c))
        => Effective(c) /= "allow"

NoTurboOnGuardError ==
    \A c \in Commands :
        guard_error[c] => Effective(c) /= "allow"

DenyMonotone ==
    \A c \in Commands :
        Rank(AddedDenyEffective(c)) <= Rank(Effective(c))

OverrideClosed == ResolvedCatalogue /= "literal"

OverrideFallsBack ==
    (has_override /\ ~(requested \subseteq supplied) /\ CatalogueGate)
    => ResolvedCatalogue = "code"

OverrideApplies ==
    (has_override /\ requested \subseteq supplied)
    => ResolvedCatalogue = "override"

OverrideRuntimeExtends ==
    \A supply \in SUBSET Tokens :
        (has_override /\ requested \subseteq supply)
        => ResolvedWith(supply) = "override"

====
