------------------------------ MODULE Handoff ------------------------------
\* One arm, one transfer, A's request 42 already in flight, B's 43 pending.
\* The pack learns of revocation separately from the supervisor.
CONSTANT CheckGeneration
VARIABLES owner, generation, request42, report, eligible, staleTrace, started43
vars == <<owner, generation, request42, report, eligible, staleTrace, started43>>

TargetGeneration == 8

Init ==
    /\ owner = "A"
    /\ generation = 7
    /\ request42 = "in flight"
    /\ report = "none"
    /\ eligible = FALSE
    /\ staleTrace = "none"
    /\ started43 = FALSE

RevokeA ==
    /\ owner = "A"
    /\ owner' = "transferring"
    /\ UNCHANGED <<generation, request42, report, eligible, staleTrace, started43>>

Deliver42 ==
    /\ request42 = "in flight"
    /\ request42' = IF CheckGeneration /\ generation # 7
                    THEN "rejected" ELSE "running"
    /\ UNCHANGED <<owner, generation, report, eligible, staleTrace, started43>>

End42 ==
    /\ request42 = "running"
    /\ request42' = "ended"
    /\ UNCHANGED <<owner, generation, report, eligible, staleTrace, started43>>

InvalidateOldGeneration ==
    /\ owner = "transferring"
    /\ generation = 7
    /\ generation' = TargetGeneration
    /\ UNCHANGED <<owner, request42, report, eligible, staleTrace, started43>>

ReceiveConfirmation(installedGeneration) ==
    eligible' = (eligible \/ installedGeneration = TargetGeneration)

ReceiveStaleConfirmation ==
    /\ owner = "transferring"
    /\ staleTrace = "none"
    /\ ReceiveConfirmation(7)
    /\ staleTrace' = "received"
    /\ UNCHANGED <<owner, generation, request42, report, started43>>

ReportRetirement ==
    /\ generation = TargetGeneration
    /\ request42 # "running"
    /\ report = "none"
    /\ \/ /\ report' = "confirmed"
          /\ ReceiveConfirmation(generation)
       \/ /\ report' = "lost"
          /\ UNCHANGED eligible
    /\ UNCHANGED <<owner, generation, request42, staleTrace, started43>>

RefuseAfterStale ==
    /\ owner = "transferring"
    /\ staleTrace = "received"
    /\ report = "none"
    /\ ~eligible
    /\ staleTrace' = "refused"
    /\ UNCHANGED <<owner, generation, request42, report, eligible, started43>>

GrantB ==
    /\ owner = "transferring"
    /\ eligible
    /\ owner' = "B"
    /\ UNCHANGED <<generation, request42, report, eligible, staleTrace, started43>>

Start43 ==
    /\ owner = "B"
    /\ ~started43
    /\ started43' = TRUE
    /\ UNCHANGED <<owner, generation, request42, report, eligible, staleTrace>>

\* End of the trial, including the intentional wait after a lost report.
Done ==
    /\ started43 \/ report = "lost"
    /\ request42 \in {"rejected", "ended"}
    /\ UNCHANGED vars

Next ==
    \/ RevokeA \/ Deliver42 \/ End42 \/ InvalidateOldGeneration
    \/ ReceiveStaleConfirmation \/ RefuseAfterStale
    \/ ReportRetirement \/ GrantB \/ Start43 \/ Done

NoOldWorkAfterGrant == owner = "B" => request42 # "running"
GrantNeedsConfirmation == owner = "B" => report = "confirmed"
EligibilityMatchesReport == eligible = (report = "confirmed")
StartNeedsGrant == started43 => owner = "B"

\* These are intentionally false properties for witnessing reachable cases.
NoGrantAfterStaleRefusal ==
    ~(staleTrace = "refused" /\ owner = "B" /\ report = "confirmed")
NoLostReport == report # "lost"
NoSuccessfulHandoff == ~(started43 /\ request42 = "rejected")
NoStartInRevocationGap ==
    ~(owner = "transferring" /\ generation = 7 /\ request42 = "in flight"
      /\ ENABLED (Next /\ request42' = "running"))
============================================================================
