"""Which version of this app took a measurement, for saved settings files."""

from pathlib import Path

from app.config import PROJECT_ROOT


def app_version(root: Path = PROJECT_ROOT) -> str:
    """Return the checked-out git commit, e.g. ``feature/x@1a2b3c4d5e6f``.

    Reads ``.git`` directly (no subprocess). Returns ``"unknown"`` when the
    app does not run from a git checkout or the reference cannot be found.
    """
    git = root / ".git"
    try:
        head = (git / "HEAD").read_text(encoding="utf-8").strip()
        if not head.startswith("ref: "):
            return head[:12]  # detached HEAD: the commit itself
        ref = head.removeprefix("ref: ")
        branch = ref.removeprefix("refs/heads/")
        ref_file = git / ref
        if ref_file.is_file():
            return f"{branch}@{ref_file.read_text(encoding='utf-8').strip()[:12]}"
        for line in (git / "packed-refs").read_text(encoding="utf-8").splitlines():
            commit, _, name = line.partition(" ")
            if name == ref:
                return f"{branch}@{commit[:12]}"
    except OSError:
        pass
    return "unknown"
