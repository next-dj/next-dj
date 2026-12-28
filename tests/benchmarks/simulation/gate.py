import argparse
import asyncio
import hashlib
import io
import json
import sys
import tarfile
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import NamedTuple


HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]
HELD = ROOT / ".benchmarks" / "simulation"
SUITE = "tests/benchmarks"
LOCKED = ("pyproject.toml", "uv.lock", "README.md")
OWN = ("Dockerfile", "measure.sh", "costs.py")

# The slowest shards lead, so two containers finish at about the same time.
SHARDS = (3, 1, 2, 4)

# The loss CodSpeed fails a pull request at, so both checks draw one line.
THRESHOLD = 0.10

type Costs = dict[str, int]


class Change(NamedTuple):
    """The cost of one bench on both sides, a negative `gain` meaning it got slower."""

    bench: str
    base: int
    head: int

    @property
    def gain(self) -> float:
        """Return the change the way CodSpeed reports it."""
        return self.base / self.head - 1


def changes(base: Mapping[str, int], head: Mapping[str, int]) -> list[Change]:
    """Return the benches of both sides that moved past the threshold, worst first."""
    shared = (Change(name, base[name], head[name]) for name in base.keys() & head)
    return sorted(
        (change for change in shared if abs(change.gain) >= THRESHOLD),
        key=lambda change: (change.gain, change.bench),
    )


async def _run(*command: str, stdin: bytes | None = None) -> bytes:
    """Return what `command` printed, ending the gate when it fails."""
    process = await asyncio.create_subprocess_exec(
        *command,
        cwd=ROOT,
        stdin=asyncio.subprocess.DEVNULL if stdin is None else asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    printed, errors = await process.communicate(stdin)
    if process.returncode:
        output = errors.decode(errors="replace")[-4000:]
        sys.exit(f"{' '.join(command[:3])} failed\n{output}")
    return printed


async def _text(*command: str) -> str:
    return (await _run(*command)).decode().strip()


def _packed(files: Mapping[str, bytes]) -> bytes:
    """Return a tar of `files`, the same bytes for the same content."""
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w") as tar:
        for name, content in sorted(files.items()):
            entry = tarfile.TarInfo(name)
            entry.size = len(content)
            tar.addfile(entry, io.BytesIO(content))
    return buffer.getvalue()


async def _working_tree() -> dict[str, bytes]:
    """Return every file of the checkout git does not ignore, edits included."""
    listed = await _text("git", "ls-files", "-z", "-co", "--exclude-standard")
    names = [name for name in listed.split("\0") if (ROOT / name).is_file()]
    return {name: (ROOT / name).read_bytes() for name in names}


async def _image(locked: Mapping[str, bytes]) -> str:
    """Return the tag of the image with the `locked` dependencies, built once."""
    own = {name: (HERE / name).read_bytes() for name in OWN}
    context = _packed({**locked, **own})
    tag = f"nextdj-simulation:{hashlib.sha256(context).hexdigest()[:16]}"
    if not await _text("docker", "images", "-q", tag):
        await _run("docker", "build", "-q", "-t", tag, "-", stdin=context)
    return tag


def _runs(paths: Sequence[str]) -> list[tuple[str, ...]]:
    """Return the pytest arguments of each container, the CI shards without `paths`."""
    if paths:
        return [tuple(paths)]
    return [(SUITE, f"--bench-shard={shard}/{len(SHARDS)}") for shard in SHARDS]


async def _measured(
    image: str, tree: bytes, runs: Sequence[Sequence[str]], slots: asyncio.Semaphore
) -> Costs:
    """Return the costs of `tree`, one container per run and `slots` of them at once."""

    async def costs(arguments: Sequence[str]) -> Costs:
        command = ("docker", "run", "--rm", "-i", image, *arguments)
        async with slots:
            found: Costs = json.loads(await _run(*command, stdin=tree))
        return found

    parts = await asyncio.gather(*map(costs, runs))
    return {name: cost for part in parts for name, cost in part.items()}


async def _base(base: str, paths: Sequence[str], slots: asyncio.Semaphore) -> Costs:
    """Return the costs of the commit `base`, kept since a commit never changes."""
    locked = {name: await _run("git", "show", f"{base}:{name}") for name in LOCKED}
    image = await _image(locked)
    there = await _text("git", "ls-tree", "-r", "-t", "--name-only", base)
    names = set(there.splitlines())
    old = [path for path in paths if path.partition("::")[0].rstrip("/") in names]
    if paths and not old:
        return {}
    runs = _runs(old)
    key = hashlib.sha256(json.dumps([base, image, runs]).encode()).hexdigest()
    held = HELD / f"{key[:32]}.json"
    if held.exists():
        kept: Costs = json.loads(held.read_text())
        return kept
    costs = await _measured(image, await _run("git", "archive", base), runs, slots)
    HELD.mkdir(parents=True, exist_ok=True)
    held.write_text(json.dumps(costs))
    return costs


async def _head(paths: Sequence[str], slots: asyncio.Semaphore) -> Costs:
    """Return the costs of the working tree."""
    files = await _working_tree()
    image = await _image({name: files[name] for name in LOCKED})
    return await _measured(image, _packed(files), _runs(paths), slots)


async def compare(ref: str, paths: Sequence[str], jobs: int) -> tuple[Costs, Costs]:
    """Return the costs of the merge base with `ref` and of the working tree."""
    slots = asyncio.Semaphore(jobs)
    base = await _text("git", "merge-base", "HEAD", ref)
    return await asyncio.gather(_base(base, paths, slots), _head(paths, slots))


def main() -> int:
    """Fail when a bench of the working tree costs more than CodSpeed lets pass."""
    parser = argparse.ArgumentParser()
    parser.add_argument("paths", nargs="*")
    parser.add_argument("--base", default="origin/main")
    parser.add_argument("--jobs", type=int, default=2)
    options = parser.parse_args()
    base, head = asyncio.run(compare(options.base, options.paths, options.jobs))
    moved = changes(base, head)
    slower = sum(change.gain < 0 for change in moved)
    for change in moved:
        costs = f"{change.base:>10} {change.head:>10}"
        sys.stdout.write(f"{change.gain:+8.1%} {costs}  {change.bench}\n")
    sys.stdout.write(f"{len(head)} measured, {slower} slower by 10% or more\n")
    return 1 if slower else 0


if __name__ == "__main__":
    sys.exit(main())
