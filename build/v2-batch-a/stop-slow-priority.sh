#!/bin/bash
pid=10194
if [[ -r /proc/$pid/cmdline ]] && tr '\0' ' ' </proc/$pid/cmdline | grep -Fq 'benchmarks/run_v2_batch_a.py priority batch-a'; then
  kill -TERM "$pid"
fi
