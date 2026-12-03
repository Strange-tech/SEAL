"""Choose a wall-anchor update from an observed scene constraint failure."""

import argparse
import json
from pathlib import Path

from provider import Provider


def select(evidence, provider, model):
    candidates = evidence["candidates"]
    candidate_ids = [entry["id"] for entry in candidates]
    if not candidate_ids:
        raise ValueError("No mount locations were supplied.")
    tool = {"type": "function", "function": {
        "name": "select_anchor",
        "description": "Choose one of the supplied positions on the same support surface.",
        "parameters": {
            "type": "object",
            "properties": {
                "candidate_id": {"type": "string", "enum": candidate_ids},
                "reason": {"type": "string"},
            },
            "required": ["candidate_id", "reason"],
        },
    }}
    reply = Provider(provider, model=model).send([
        {"role": "system", "content":
         "You are LayoutAgent selecting one alternative anchor for the same assembly. Call select_anchor once. "
         "Use the user task, geometry witness and permitted options. Preserve all existing furniture, the viewing "
         "references and the support surface. Prefer verified positions and minimal movement, unless the "
         "user goal justifies a different tradeoff. Image feedback is an advisory observation. "
         "A candidate marked unverified requires a new asset attempt."},
        {"role": "user", "content": json.dumps(evidence, ensure_ascii=False)},
    ], [tool])
    calls = reply["choices"][0]["message"].get("tool_calls") or []
    if len(calls) != 1 or calls[0]["function"]["name"] != "select_anchor":
        raise ValueError("LayoutAgent did not select one offered anchor.")
    selection = json.loads(calls[0]["function"]["arguments"])
    if selection.get("candidate_id") not in candidate_ids or not isinstance(selection.get("reason"), str):
        raise ValueError("LayoutAgent returned an invalid anchor decision.")
    return selection


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("input", type=Path)
    parser.add_argument("--provider", required=True)
    parser.add_argument("--model", required=True)
    args = parser.parse_args()
    print(json.dumps(select(json.loads(args.input.read_text(encoding="utf-8")), args.provider, args.model),
                     ensure_ascii=False))


if __name__ == "__main__":
    main()
