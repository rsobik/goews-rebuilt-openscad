import asyncio
from async_lru import alru_cache
from functools import lru_cache
import logging
from pathlib import Path
import subprocess
import time

from server.generation import generation_fingerprint
from server.model_cache import cache_budget, cache_directory, open_memory


logger = logging.getLogger("openscad")


top_dir = (Path(__file__) / "../..").resolve()
RENDER_BACKEND = "manifold"
EXPORT_FORMAT = "stl"


class OpenSCADError(Exception):
    pass


def openscad_failure(stderr: bytes, action: str) -> OpenSCADError:
    """Log the full OpenSCAD output and return an error carrying its first ERROR line."""
    output = stderr.decode(errors="replace")
    logger.error(f"OpenSCAD {action} failed: {output}")
    detail = next((line for line in output.splitlines() if line.startswith("ERROR:")), None)
    return OpenSCADError(detail or f"{action} failed")


# Allow up to 32 processes at once
process_semaphore = asyncio.Semaphore(32)


def parameter_definitions(params: dict) -> tuple:
    """Canonicalize the effective -D arguments, not the raw request JSON."""
    definitions = []
    for name, value in sorted(params.items()):
        if value is None:
            continue
        if isinstance(value, str):
            value = f'"{value}"'
        elif isinstance(value, bool):
            value = str(value).lower()
        elif isinstance(value, float) and value.is_integer():
            value = str(int(value))
        else:
            value = str(value)
        definitions.append((name, value))
    return tuple(definitions)


async def build(model_file: str, **params) -> bytes:
    """Return a versioned artifact, or generate it once for concurrent callers."""
    if not params:
        raise OpenSCADError("No parameters given")
    definitions = parameter_definitions(params)
    budget = cache_budget()
    generation = None
    if budget:
        try:
            generation = await asyncio.to_thread(generation_fingerprint, top_dir)
        except (OSError, subprocess.SubprocessError) as exc:
            logger.warning("model_cache fingerprint unavailable; bypassing cache: %s", exc)
    return await _cached_build(
        top_dir, model_file, definitions, generation, cache_directory(), budget,
    )


# Keep only in-flight tasks, not a second entry-count-limited collection of STL
# bytes. async-lru shields a shared render when one waiting client disconnects.
@alru_cache(maxsize=None, ttl=0)
async def _cached_build(
    project: Path, model_file: str, definitions: tuple,
    generation: str | None, directory: Path, budget: int,
) -> bytes:
    async with process_semaphore:
        if generation is None:
            return await asyncio.to_thread(
                _render, project, model_file, definitions, RENDER_BACKEND, EXPORT_FORMAT,
            )
        return await asyncio.to_thread(
            _load_or_render, project, model_file, definitions, generation, directory, budget,
        )


class _UncachedResult(Exception):
    """Return the render to the caller without letting Memory persist it."""

    def __init__(self, stl: bytes):
        self.stl = stl


@lru_cache(maxsize=4)
def _model_cache(directory: Path, budget: int):
    memory = open_memory(directory)
    memory.reduce_size(bytes_limit=budget)
    return memory, memory.cache(_render_version, ignore=["budget"])


def _load_or_render(
    project: Path, model_file: str, definitions: tuple, generation: str, directory: Path, budget: int,
) -> bytes:
    args = (project, model_file, definitions, RENDER_BACKEND, EXPORT_FORMAT)
    try:
        memory, cached = _model_cache(directory, budget)
        hit = cached.check_call_in_cache(*args, generation, budget)
        result = cached(*args, generation, budget)
    except _UncachedResult as exc:
        return exc.stl
    except OSError as exc:
        logger.warning("model_cache unavailable; bypassing cache: %s", exc)
        return _render(*args)

    logger.info("model_cache %s model=%s bytes=%d", "hit" if hit else "miss", model_file, len(result))
    if not hit:
        try:
            memory.reduce_size(bytes_limit=budget)
        except OSError as exc:
            logger.warning("model_cache cleanup failed: %s", exc)
    return result


def _render_version(
    project: Path, model_file: str, definitions: tuple, backend: str, output_format: str,
    generation: str, budget: int,
) -> bytes:
    result = _render(project, model_file, definitions, backend, output_format)
    if not result or len(result) > budget:
        raise _UncachedResult(result)
    try:
        unchanged = generation_fingerprint(project) == generation
    except (OSError, subprocess.SubprocessError) as exc:
        logger.warning("model_cache cannot verify inputs: %s", exc)
        unchanged = False
    if not unchanged:
        raise _UncachedResult(result)
    return result


def _render(
    project: Path, model_file: str, definitions: tuple, backend: str, output_format: str,
) -> bytes:
    cmd = [
        "openscad",
        "--backend",
        backend,
        str(project / model_file),
        "-o",
        "-",
        "--export-format",
        output_format,
    ]
    for name, value in definitions:
        cmd += ["-D", f"{name}={value}"]

    started = time.monotonic()
    try:
        proc = subprocess.run(cmd, capture_output=True)
    except OSError as exc:
        raise OpenSCADError("Model generation failed") from exc
    if proc.returncode != 0:
        raise openscad_failure(proc.stderr, "Model generation")
    logger.info("model_cache render model=%s seconds=%.3f", model_file, time.monotonic() - started)
    return proc.stdout


@alru_cache(maxsize=256)
async def render_screenshot(model_file: str, width: int = 800, height: int = 600, **params) -> bytes:
    """Render a PNG screenshot of the model with given parameters."""
    if not params:
        raise OpenSCADError("No parameters given")

    cmd = [
        "openscad",
        "--backend",
        "manifold",
        "--render",
        "--imgsize",
        f"{width}x{height}",
        "--projection",
        "ortho",
        "-o",
        "-",
        str(top_dir / model_file),
    ]
    for name, value in params.items():
        if value is not None:
            if isinstance(value, str):
                cmd += ["-D", f'{name}="{value}"']
            elif isinstance(value, bool):
                cmd += ["-D", f'{name}={str(value).lower()}']
            else:
                cmd += ["-D", f"{name}={value}"]

    async with process_semaphore:
        try:
            proc = await asyncio.create_subprocess_exec(
                *cmd, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE
            )
            stdout, stderr = await proc.communicate()
        except asyncio.CancelledError:
            proc.kill()
            raise
        except Exception:
            proc.kill()
            logger.exception("Got exception running openscad")
            raise OpenSCADError("Screenshot generation failed")

    if proc.returncode != 0:
        raise openscad_failure(stderr, "Screenshot generation")

    return stdout
