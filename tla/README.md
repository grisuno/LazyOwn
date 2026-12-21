# TLA+ models of LazyOwn protocols

Model checking for the noisy layer that pytest only samples: protocol
properties of the C2/beacon lifecycle, checked exhaustively over the model
instead of depending on scheduling luck.

## Beacon tasking

`BeaconLifecycle.tla` models the tasking path as shipped today by
`lazyc2/beacons/service.py` and `lazyc2/beacons/store.py`:

- the operator queues commands per client (`_queue_commands` deduplicates
  against pending entries only);
- a poll pops the head and encrypts it to the beacon (`send_command` ->
  `pop_next`): delivery removes the command from the queue;
- nothing acknowledges delivery, and a crashed beacon loses whatever it was
  handed.

`BeaconLifecycleAcked.tla` is the repaired protocol: the queue keeps a
command until its report acks it, a poll may redeliver the head, execution is
deduplicated by command id, and crashes are bounded (a real beacon crashes
finitely often, so fairness over poll/execute/ack is the right liveness
assumption).

## Results (TLC, 2 clients x 2 commands)

| Model | Property | Verdict |
| --- | --- | --- |
| BeaconLifecycle | `NoDoubleExecution` | **violated**: a command can run twice (the dedupe only looks at pending entries) |
| BeaconLifecycle | `NoLoss` | **violated**: poll, crash before execute, command gone forever |
| BeaconLifecycleAcked `Dedupe = TRUE` | `NoLoss` + `NoDoubleExecution` | holds over 6075 distinct states (implemented: beacon id memory) |
| BeaconLifecycleAcked `Dedupe = FALSE` | `NoLoss` | holds: this is the implemented C2-side fix (retain + ack + timeout) |
| BeaconLifecycleAcked `Dedupe = FALSE` | `NoDoubleExecution` | **violated**: the redelivery window can execute a command twice |

Both layers are implemented: LazyOwn retains the command until the report
acks it and redelivers after a timeout (`Dedupe = FALSE` row: no loss), and
the BlackSandBeacon variants dedupe redelivered command ids in a bounded
in-memory ring (`Dedupe = TRUE` row). The model assumes unbounded id memory:
a redelivery older than the ring, or a beacon restart, degrades to the
at-least-once window again.

The loss window is pinned as a pytest characterization test:
`tests/test_beacons_store.py::TestCommandQueue::test_delivered_command_is_lost_on_beacon_crash`.

## Auto loop

`LoopLifecycle.tla` models the autonomous loop's state machine
(`modules/loop/task_fsm.py`), planner intents, worker claims with leases
(`modules/loop/leases.py`), retained redelivery and the round budget:

- the planner queues an intent once (`Plan`);
- a worker claims it (`Claim`) while the lease is free and the round budget
  lasts;
- a retained delivery may redeliver an in-play intent without releasing the
  lease (`Redeliver`), exactly like the C2 command queue;
- the report settles the intent and releases the lease (`Settle`);
- the task status follows the FSM: active -> active, active -> terminal,
  terminal -> running (operator revive).

| Model | Property | Verdict |
| --- | --- | --- |
| LoopLifecycle `LeasesOK = TRUE` | `NoDoubleClaim`, `LeaseMatchesInPlay`, `SettledIsFinal`, `RoundsBounded`, `StatusKnown` | holds over 200 distinct states |
| LoopLifecycle `LeasesOK = FALSE` | `NoDoubleClaim` | **violated**: a redelivered intent is claimed twice (witness config: the lease guard is what prevents it) |

The no-lease config is a deliberate counterexample witness: run it to
confirm the checker still finds the trace.

## Lease fencing and beacon queue replay

`LeaseFencing.tla` models the fencing-token change in
`modules/loop/leases.py`: expiry, release and sweep let a new worker claim
and increment the persistent token counter (`loop_lease_tokens`), while a
stale owner still holding the old token attempts an operation (`StaleOp`).
`Fencing = TRUE` rejects the stale operation; `Fencing = FALSE` is the
pre-change tokenless witness.

`BeaconPlanLedger.tla` models `queue_beacon_command`/plan-ledger recovery in
`modules/beacon_loop.py`: a crash after the queue write but before the ledger
save leaves the command queued, and restart replays it. With `Dedupe = TRUE`
the queue count stays one; `Dedupe = FALSE` models the old duplicate append.

| Model | Property | Verdict |
| --- | --- | --- |
| LeaseFencing `Fencing = TRUE` | `OwnerHasCurrentToken`, `NoStaleOperations` | holds (19 distinct states) |
| LeaseFencing `Fencing = FALSE` | `NoStaleOperations` | **violated**: a stale token can operate after reclaim |
| BeaconPlanLedger `Dedupe = TRUE` | `NoDuplicateQueued`, `LedgerSubsetQueue`, `DrainedSubsetQueue` | holds: crash, partial write, concurrent writers and drain stay idempotent |
| BeaconPlanLedger `Dedupe = FALSE` | `NoDuplicateQueued` | **violated**: crash + replay appends the same command twice |
| BeaconProtocol `ReplayCheck = TRUE` | `NoReplayAccepted`, `CounterMonotonic`, `SessionBound` | holds: LazyBeacon/2 counters reject replay and rotation resets the session |
| BeaconProtocol `ReplayCheck = FALSE` | `NoReplayAccepted` | **violated**: legacy receiver accepts a replayed frame |
| BeaconMutation `StrictGates = TRUE` | `PromotionRequiresOracle`, `OnlyCleanPromoted` | holds: promotion requires canary, telemetry, ground truth and beacon_loop |
| BeaconMutation `StrictGates = FALSE` | `OnlyCleanPromoted` | **violated**: a non-clean candidate can leak into promoted coverage |

## Chain approval

`ChainApproval.tla` models `modules/chain_approval.py`: a pending record per
confirm step, operator approve/deny, deadline expiry, store errors and the
approver loop. `decide()` records a verdict with no deadline check of its
own, so the model separates the two consumers:

| Model | Property | Verdict |
| --- | --- | --- |
| ChainApproval `FailureClosed = TRUE, StrictConsumer = TRUE` | `RunNeedsConsent`, `NoLateRun` | holds (2080 distinct states) |
| ChainApproval `FailureClosed = FALSE` | `RunNeedsConsent` | **violated**: a store error approves without operator consent |
| ChainApproval `StrictConsumer = FALSE` | `NoLateRun` | **violated**: a reader that only checks `status = approved` runs a late approval (the record stays approved after the deadline) |

## Token budget

`TokenBudget.tla` models the `modules/loop/tokens.py` guard: the budget is
checked *before* a call, the wrap-up reserve keeps the last tokens aside.

| Model | Property | Verdict |
| --- | --- | --- |
| TokenBudget `Cost = 2` | `HardCap`, `WrapupKeepsReserve` | holds |
| TokenBudget `Cost = 7` | `HardCap` | **violated**: one call can overshoot the hard cap and eat the wrap-up reserve (the guard checks before the call, it cannot know the call size) |

## Running

```bash
cd tla
./check.sh
```

`check.sh` downloads `tla2tools.jar` (Java 11+) on first use. TLC artifacts
(`states/`, `*_TTrace_*.tla`) are gitignored.

Without the JVM the same models run through the `tla` npm package
(TLA-ts, a TLC reimplementation): `npx -y tla -config LoopLifecycle.cfg
MCLoop.tla`. State counts match TLC exactly on these models.

## Adding a model

One directory entry per protocol, same shape: `<Module>.tla` (the model),
`<Module>.cfg` (constants and properties), `MC<Module>.tla` (spec wrapper
with the fairness assumption) and a row in the results table above.
Invariants are state predicates; liveness properties need a fairness
assumption in the wrapper.
