#!/usr/bin/env bash
set -eo pipefail

source "$HOME/miniconda3/etc/profile.d/conda.sh"
conda activate layout
cd "$(dirname "${BASH_SOURCE[0]}")/.."

TASK="Create a dining room with four-legged furniture and an articulated balcony door. Put a freestanding solid-top dining table near the balcony doorway, two dining chairs at it, and a sideboard on the opposite wall. The balcony door swings into the room. The door frame and moving leaf must be one asset: represent the assembly with one scene node whose type is object and whose ID is hinged_balcony_door_assembly. Use wall segments for the opening. Generate the table as one object named four_leg_dining_table, with its tabletop and four legs included."
python main.py --task "$TASK"
