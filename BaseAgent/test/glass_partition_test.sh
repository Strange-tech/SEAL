#!/usr/bin/env bash
set -eo pipefail

source "$HOME/miniconda3/etc/profile.d/conda.sh"
conda activate layout
cd "$(dirname "${BASH_SOURCE[0]}")/.."

TASK="Build a living room and study for a double glass door retrofit. An interior wall divides the two rooms and leaves a wide opening. Put a double hinged glass door assembly in the opening, with both glass leaves swinging into the study. Represent that entire assembly as one object node named double_hinged_glass_door_assembly so both hinged leaves belong to the same generated asset. Put a desk near the opening on the study side and a bookcase on the right side of the opening in the living room."
python main.py --task "$TASK"
