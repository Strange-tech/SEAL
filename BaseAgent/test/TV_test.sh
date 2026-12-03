#!/usr/bin/env bash
set -eo pipefail

source "$HOME/miniconda3/etc/profile.d/conda.sh"
conda activate layout
cd "$(dirname "${BASH_SOURCE[0]}")/.."

TASK="Create a living and dining room for the initial tabletop TV scene. Put a low TV console against the wall. On the console, place a flat-screen TV on a wide fixed pedestal stand. Keep the pedestal and screen together as one rigid asset, with a fixed connection and no swivel or tilt. Use tv_with_fixed_tabletop_stand as the TV object ID so the asset generator gets the full description. Include the whole pedestal in the TV dimensions. Put a sofa directly opposite the screen, a dining table to the front right, and a tall cabinet immediately right of the TV console on the same wall."

if [[ "${1:-}" != "--edit" ]]; then
    python main.py --task "$TASK"
    exit
fi

# Edit the exact starting scene currently shown in Room Viewer.
ROOM_ID="rec_resolve-collisions-with-the-measured-object-size_20261202_120841_908496_554fcf61"
SCENE_STEM="output/layoutagent/create-a-living-and-dining-room-for-the-initial-"
shift

# A bare --edit selects case 0. Pass further flags to BaseAgent.
if [[ "${1:-}" != "--case" ]]; then
    set -- --case 0 "$@"
fi

case "${2:-}" in
    0)
        EDIT_NAME="tv-wall-mount"
        EDIT_TASK="Mount the TV on the wall to free up the top of the TV console. I want to watch it from the sofa as usual and be able to swivel it toward the dining table during meals. Leave the tall cabinet next to it where it is."
        ;;
    1)
        EDIT_NAME="tv-case-1-cabinet-door"
        EDIT_TASK="Mount the TV on the wall so I can turn it toward the dining table during meals. While the TV is turned toward the table, I still want to be able to open the tall cabinet door all the way. Leave the cabinet where it is."
        ;;
    2)
        EDIT_NAME="tv-case-2-clear-passage"
        EDIT_TASK="Keep the wall-mounted TV as close to the wall as possible when I watch from the sofa. When I eat, I want to pull it out and turn it toward the dining table. Keep the passage between the TV console and the coffee table walkable the whole time."
        ;;
    3)
        EDIT_NAME="tv-case-3-swivel-stand"
        EDIT_TASK="Keep the TV on its current console, but free up the right half of the top so I can put things there. I want to turn the screen toward the dining table during meals. Leave the tall cabinet where it is."
        ;;
    4)
        EDIT_NAME="tv-case-4-moved-dining-table"
        EDIT_TASK="Move the dining table a little toward the tall cabinet. Then mount the TV on the wall so I can still watch from the sofa and turn the screen toward the table in its new spot. Leave the tall cabinet where it is."
        ;;
    5)
        EDIT_NAME="tv-case-5-sliding-cabinet-door"
        EDIT_TASK="Move the tall cabinet next to the dining table. A swinging door would hit the table there, so change the cabinet doors to sliding doors. Keep the cabinet body and its shelves, leave the dining table where it is, and make sure I can still get things in and out of the cabinet."
        ;;
    *)
        printf 'Usage: bash test/TV_test.sh --edit --case {0|1|2|3|4|5} [edit options]\n' >&2
        exit 2
        ;;
esac
shift 2

EDIT_OUTPUT="output/edits/$EDIT_NAME-$(date -u +%Y%m%dT%H%M%S%NZ)"

# BaseAgent delegates the layout pass via LayoutAgent --edit.
python main.py edit \
    --room-id "$ROOM_ID" \
    --layout "${SCENE_STEM}_refined.json" \
    --placements "${SCENE_STEM}_placements.json" \
    --task "$EDIT_TASK" \
    --output-dir "$EDIT_OUTPUT" \
    "$@"
