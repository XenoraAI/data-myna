"""Entry point. The app writes one JSON line with the secrets to stdin: unlike the environment or the command
line, no other program can read it there."""
import json
import os
import sys

if __name__ == "__main__":
    given = json.loads(sys.stdin.buffer.readline())
    repair = given.pop("REPAIR", "")
    os.environ.update({f"DM_{k}": v for k, v in given.items()})
    import main
    main.serve(repair)
