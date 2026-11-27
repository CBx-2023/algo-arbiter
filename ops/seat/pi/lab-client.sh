#!/bin/sh
# The seat `lab` command: the single-file D3 client mounted read-only at /app/lab/daemon/client.py.
exec python3 -B -c 'import sys; sys.argv[0] = "lab"; from lab.daemon.client import seat_main; sys.exit(seat_main())' "$@"
