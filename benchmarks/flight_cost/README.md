# What does the flight recorder cost?

Measure the Python boundary separately from the tool it wraps. This microbenchmark uses synchronous in-memory handlers returning prebuilt synthetic results. No model, network, disk I/O or sleeping is included in the timed sections.

```bash
python -S -m benchmarks.flight_cost.measure
python -S -m benchmarks.flight_cost.measure --calls 64 --rounds 21 --seed 71 --json
python -S -m unittest discover -s tests -p test_flight_cost.py -v
```

## One measurement

[Raw batches](sample.json) · [Measurement code](measure.py) · [Arithmetic and limit checks](../../tests/test_flight_cost.py)

The sample used CPython 3.12.16 on one Linux x86-64 environment. Each workload ran in 21 batches of 64 calls after one warm-up batch. Figures below are **microseconds per call**. Each entry is the median of the batch means. Brackets show the 10th and 90th percentiles of the paired overhead across batches.

| Return value | Capture minus direct | Snapshot | Reader setup | Playback |
| --- | ---: | ---: | ---: | ---: |
| Boolean | 16.8 [12.2, 32.1] | 19.3 | 16.0 | 19.2 |
| 20 nested records | 93.7 [68.5, 124.2] | 163.2 | 168.3 | 81.0 |
| 16 KiB ASCII string | 73.1 [60.2, 100.8] | 160.5 | 147.3 | 85.3 |

In this sample the nested records added more median recording time than the larger flat string. The workloads differ in both request and response shape. To estimate the cost for an application, replace the fixtures with synthetic objects that reproduce its structure and run the same command on the intended hardware.

## What the timings mean

- Each round shuffles the three workloads using a fixed seed. Direct and captured loops swap order on alternate rounds. Both call the same zero-argument handler. The paired difference is computed within each batch before taking percentiles.
- The high-resolution monotonic timer surrounds each loop. Capture includes copying inputs and outputs. The flight recorder's own per-event duration only covers part of that work.
- Snapshot copies and validates a complete recording. Reader setup constructs a new validated Playback object. Both are once-per-tape costs divided by the batch size. Playback measures consuming calls from that reader. These phases exclude file access and should only be counted when used.
- The spread describes variation among sequential batches on one machine. It is neither a confidence interval nor a per-call tail latency. Interpreter, garbage collection, host load and execution order can change it. The tests validate the arithmetic without a speed threshold.

## Limits that affect correctness

| Boundary | What happens |
| --- | --- |
| Call 1,001 | Recording rejects the call before dispatch. The first 1,000 can still be replayed. |
| Exactly 8 MiB of valid JSON | Loading succeeds. The next byte exceeds the file limit, even if it is whitespace. |
| A handler returns an 8 MiB string | The JSON envelope pushes the file over the limit. Saving fails after the handler already ran. |

The file limit does not cap live memory. Split long sessions at logical workflow boundaries and avoid storing large blobs. Check external state before retrying any write whose recording could not be saved.
