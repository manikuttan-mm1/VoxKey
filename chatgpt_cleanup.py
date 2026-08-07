#!/usr/bin/env python3
"""cleanup.command backend for OpenAI: reads OPENAI_API_KEY from the
environment, takes --model and a prompt (last positional arg), prints the
reply to stdout. Matches the same contract as `claude -p --model {model}` -
see ai_cleanup() in ptt_server.py: prompt as final argv, stdout on success,
non-zero exit on any failure so the caller falls back to the raw transcript.

Stdlib only (urllib) - no extra dependency for one small feature that most
installs will never turn on.
"""

import argparse
import json
import os
import sys
import urllib.error
import urllib.request

API_URL = "https://api.openai.com/v1/chat/completions"


def main() -> int:
    p = argparse.ArgumentParser()
    p.add_argument("--model", required=True)
    p.add_argument("prompt")
    args = p.parse_args()

    key = os.environ.get("OPENAI_API_KEY")
    if not key:
        print("OPENAI_API_KEY not set", file=sys.stderr)
        return 1

    body = json.dumps({
        "model": args.model,
        "messages": [{"role": "user", "content": args.prompt}],
    }).encode()
    req = urllib.request.Request(
        API_URL, data=body, method="POST",
        headers={"Authorization": f"Bearer {key}",
                 "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=20) as resp:
            data = json.loads(resp.read())
    except urllib.error.HTTPError as exc:
        print(f"OpenAI HTTP {exc.code}: {exc.read().decode(errors='replace')}",
              file=sys.stderr)
        return 1
    except urllib.error.URLError as exc:
        print(f"OpenAI request failed: {exc}", file=sys.stderr)
        return 1

    print(data["choices"][0]["message"]["content"].strip())
    return 0


if __name__ == "__main__":
    sys.exit(main())
