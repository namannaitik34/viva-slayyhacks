"""Deploy Viva to a Hugging Face Docker Space.

Prerequisites: `hf auth login` (a token with write access), and VIVA_API_KEY + VIVA_MODEL
in the environment or in .env. The key is stored as a Space *secret*; it is never
uploaded as a file.

Usage:
    python scripts/deploy_hf.py [space-name]
"""

from __future__ import annotations

import os
import shutil
import sys
import tempfile
from pathlib import Path

from dotenv import dotenv_values
from huggingface_hub import HfApi

ROOT = Path(__file__).resolve().parent.parent
FILES = ["Dockerfile", "requirements.txt", "LICENSE"]
DIRS = ["app"]

SPACE_README = """---
title: Viva
emoji: 📝
colorFrom: red
colorTo: gray
sdk: docker
app_port: 7860
pinned: false
license: mit
short_description: Evidence of understanding, not an AI-detector score
---

Viva checks every citation in a student essay against Crossref and OpenAlex, then runs a short
adaptive oral defence of the student's own argument.

Source code: {repo}
"""


def main() -> None:
    name = sys.argv[1] if len(sys.argv) > 1 else "viva-slayyhacks"
    env = {**dotenv_values(ROOT / ".env"), **os.environ}
    key, model = env.get("VIVA_API_KEY"), env.get("VIVA_MODEL")
    if not key or not model:
        sys.exit("VIVA_API_KEY and VIVA_MODEL must be set in the environment or .env")

    api = HfApi()
    user = api.whoami()["name"]
    repo_id = f"{user}/{name}"
    api.create_repo(repo_id, repo_type="space", space_sdk="docker", exist_ok=True, private=False)
    api.add_space_secret(repo_id, "VIVA_API_KEY", key)
    api.add_space_secret(repo_id, "VIVA_MODEL", model)
    api.add_space_variable(repo_id, "VIVA_DEMO", "0")
    api.add_space_variable(repo_id, "VIVA_RATE_LIMIT_PER_HOUR", env.get("VIVA_RATE_LIMIT_PER_HOUR") or "60")

    with tempfile.TemporaryDirectory() as tmp:
        t = Path(tmp)
        for f in FILES:
            shutil.copy2(ROOT / f, t / f)
        for d in DIRS:
            shutil.copytree(ROOT / d, t / d, ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
        (t / "README.md").write_text(
            SPACE_README.format(repo="https://github.com/namannaitik34/viva-slayyhacks"), encoding="utf-8"
        )
        api.upload_folder(folder_path=tmp, repo_id=repo_id, repo_type="space",
                          commit_message="Deploy Viva", delete_patterns=["app/**"])

    print(f"Space: https://huggingface.co/spaces/{repo_id}")
    print(f"App:   https://{user.lower()}-{name.lower()}.hf.space")


if __name__ == "__main__":
    main()
