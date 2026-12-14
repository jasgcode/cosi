------------------------------ MODULE Handoff ------------------------------
\* One arm, one transfer, A's request 42 already in flight, B's 43 pending.
\* The pack learns of revocation separately from the supervisor.
CONSTANT CheckGeneration
VARIABLES owner, generation, request42, report, started43
vars == <<owner, generation, request42, report, started43>>

Init ==
    /\ owner = "A"
    /\ generation = 7
    /\ request42 = "in flight"
    /\ report = "none"
    /\ started43 = FALSE

RevokeA ==
    /\ owner = "A"
    /\ owner' = "transferring"
    /\ UNCHANGED <<generation, request42, report, started43>>

Deliver42 ==
    /\ request42 = "in flight"
    /\ request42' = IF CheckGeneration /\ generation # 7
                    THEN "rejected" ELSE "running"
    /\ UNCHANGED <<owner, generation, report, started43>>

End42 ==
    /\ request42 = "running"
    /\ request42' = "ended"
    /\ UNCHANGED <<owner, generation, report, started43>>

InvalidateOldGeneration ==
    /\ owner = "transferring"
    /\ generation = 7
    /\ generation' = 8
    /\ UNCHANGED <<owner, request42, report, started43>>

ReportRetirement ==
    /\ generation = 8
    /\ request42 # "running"
    /\ report = "none"
    /\ report' \in {"confirmed", "lost"}
    /\ UNCHANGED <<owner, generation, request42, started43>>

GrantB ==
    /\ owner = "transferring"
    /\ report = "confirmed"
    /\ owner' = "B"
    /\ UNCHANGED <<generation, request42, report, started43>>

Start43 ==
    /\ owner = "B"
    /\ ~started43
    /\ started43' = TRUE
    /\ UNCHANGED <<owner, generation, request42, report>>

\* End of the trial, including the intentional wait after a lost report.
Done ==
    /\ started43 \/ report = "lost"
    /\ request42 \in {"rejected", "ended"}
    /\ UNCHANGED vars

Next ==
    \/ RevokeA \/ Deliver42 \/ End42 \/ InvalidateOldGeneration
    \/ ReportRetirement \/ GrantB \/ Start43 \/ Done

NoOldWorkAfterGrant == owner = "B" => request42 # "running"
GrantNeedsConfirmation == owner = "B" => report = "confirmed"
StartNeedsGrant == started43 => owner = "B"

\* These are intentionally false properties for witnessing reachable cases.
NoLostReport == report # "lost"
NoSuccessfulHandoff == ~(started43 /\ request42 = "rejected")
NoStartInRevocationGap ==
    ~(owner = "transferring" /\ generation = 7 /\ request42 = "in flight"
      /\ ENABLED (Next /\ request42' = "running"))
============================================================================
