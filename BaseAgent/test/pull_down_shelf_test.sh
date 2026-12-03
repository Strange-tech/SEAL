#!/usr/bin/env bash
set -eo pipefail

source "$HOME/miniconda3/etc/profile.d/conda.sh"
conda activate layout
cd "$(dirname "${BASH_SOURCE[0]}")/.."

TASK="Build a kitchen for a wall cabinet shelf retrofit. Put a long countertop with an inset sink against the wall. Model the tall curved faucet over the left-side sink as one object, and leave the right side of the counter clear. Hang a two-bay wall cabinet above it, with hinged doors and a fixed cup shelf in the left bay over the sink. Keep that cabinet, its doors and the fixed shelf together as one object node named hinged_cabinet_fixed_left_shelf so they are generated in the same asset."
python main.py --task "$TASK"
