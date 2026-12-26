# Project Rules

## Benchmark runs

- NEVER run or invoke the benchmark with `MODE=final` (including `bash run-benchmark.sh`, `ENGINE_CMD`, or helper scripts that set `MODE=final`). Only `MODE=check` and `MODE=practice` are allowed. Do not use `MODE=final` under any circumstances.
- NEVER run `MODE=practice` (including helper scripts that set `MODE=practice`) without asking the user and getting explicit approval in the immediately preceding message. Practice runs consume the team's limited quota. `MODE=check` is local/offline and does not consume practice quota.
