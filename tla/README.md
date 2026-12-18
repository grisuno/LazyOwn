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
| BeaconLifecycleAcked `Dedupe = TRUE` | `NoLoss` + `NoDoubleExecution` | holds over 6075 distinct states |
| BeaconLifecycleAcked `Dedupe = FALSE` | `NoLoss` | holds: this is the implemented C2-side fix (retain + ack + timeout) |
| BeaconLifecycleAcked `Dedupe = FALSE` | `NoDoubleExecution` | **violated**: the redelivery window can execute a command twice |

The implemented protocol is the `Dedupe = FALSE` row: LazyOwn retains the
command until the report acks it and redelivers after a timeout, so loss is
gone; closing the remaining redelivery window needs executor-side id dedupe
(`Dedupe = TRUE`, a beacon change).

The loss window is pinned as a pytest characterization test:
`tests/test_beacons_store.py::TestCommandQueue::test_delivered_command_is_lost_on_beacon_crash`.

## Running

```bash
cd tla
./check.sh
```

`check.sh` downloads `tla2tools.jar` (Java 11+) on first use. TLC artifacts
(`states/`, `*_TTrace_*.tla`) are gitignored.

## Adding a model

One directory entry per protocol, same shape: `<Module>.tla` (the model),
`<Module>.cfg` (constants and properties), `MC<Module>.tla` (spec wrapper
with the fairness assumption) and a row in the results table above.
Invariants are state predicates; liveness properties need a fairness
assumption in the wrapper.
