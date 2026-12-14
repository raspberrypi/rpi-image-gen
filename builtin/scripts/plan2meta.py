#!/usr/bin/env python3

# Load the JSON layer plan produced by the pipeline and write it out in
# key-value format for consumption in a new directory:
#   order               one <name>-<version> entry per layer, in build order
#   <name>-<version>.meta  that layer's fields as KEY=value lines
# Values are literal: no quoting, no expansion.

import json
import os
import sys

if len(sys.argv) != 3:
    sys.exit(f"usage: {sys.argv[0]} <in.plan> <outdir>")

plan_path, outdir = sys.argv[1], sys.argv[2]

with open(plan_path, encoding="utf-8") as fh:
    plan = json.load(fh)

os.mkdir(outdir)

entries = []
for layer in plan["layers"]:
    metadata = layer["metadata"]
    # The fields we write per-layer for consumers
    fields = {
        "NAME": metadata["X-Env-Layer-Name"],
        "VERSION": metadata["X-Env-Layer-Version"],
        "SOURCE": layer["source"],
        "SOURCESTEM": layer["stempath"],
        "RESOLVED": layer["resolved"],
        "WORKDIR": layer["workdir"],
        "UUID": layer["uuid"],
        "REQUIRES": " ".join(
            f"{dep['name']}-{dep['version']}" for dep in metadata["X-Env-Layer-Requires"]
        ),
    }
    entry = f"{fields['NAME']}-{fields['VERSION']}"
    fields["HOOKPATH"] = ":".join(layer["hookpath"])
    fields["GLOBALPATH"] = ":".join(layer["globalpath"])
    lines = []
    for key, value in fields.items():
        if "\n" in value:
            sys.exit(f"{plan_path}: {entry}: {key} contains a newline")
        lines.append(f"{key}={value}\n")
    with open(os.path.join(outdir, f"{entry}.meta"), "w", encoding="utf-8") as fh:
        fh.writelines(lines)
    entries.append(entry)

with open(os.path.join(outdir, "order"), "w", encoding="utf-8") as fh:
    fh.writelines(f"{entry}\n" for entry in entries)
