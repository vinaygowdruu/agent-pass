"""Check a receipt anywhere, without the database: python -m agent_pass.verify PUBLIC_KEY receipt.txt"""

import json
import sys
from pathlib import Path

from agent_pass.signing import unseal


def main(public: str, file: str) -> int:
    content = unseal(public, "receipt", Path(file).read_text("utf-8"))
    print(
        json.dumps(content, indent=2, ensure_ascii=False)
        if content
        else "Not genuine. It was changed, or another key signed it."
    )
    return 0 if content else 1


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main(*sys.argv[1:3]))
