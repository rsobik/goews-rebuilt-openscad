# Model generation cache

The STL cache sits behind `server.openscad.build()`.
`generation.py` fingerprints generation inputs, `model_cache.py` configures joblib,
and `openscad.py` coordinates cache access and rendering.
The Makefile's prebuilt `build/` catalog is separate and is not consulted.
PNG screenshots use a separate in-memory cache.

See the [part generator documentation](../README.md#generated-model-cache)
for configuration and deployment requirements.

## Cache identity and invalidation

Keys hash the model identity, sorted effective OpenSCAD parameters,
backend/export format, and a generation fingerprint.
Omitted API defaults and explicit equivalent values share an artifact,
including integer-valued floats;
booleans and strings remain distinct from numbers.
`None` values are omitted because they do not produce a `-D` argument.
List order is preserved rather than assuming geometric equivalence.
Download filenames are not cache keys.

The fingerprint covers project SCAD sources and common imported asset formats,
source trees in OpenSCAD's reported library search paths,
the renderer executable and its reported build information,
and `GOEWS_GENERATOR_REVISION`.
Project scans exclude hidden directories, `build/`, `venv/`, `frontend/`,
and `__pycache__/`.
Library scans exclude hidden directories and follow library-directory symlinks.
Each request rechecks the source trees;
unchanged file hashes are memoized using file identity, size, and timestamps.
Source additions, removals, and edits invalidate existing keys,
and a render whose fingerprint changes while it runs is not stored.
This deliberately invalidates the whole generation cache,
rather than maintaining per-model dependency graphs.

OpenSCAD search paths and build information come from `openscad --info`
(see the [command-line manual](https://en.wikibooks.org/wiki/OpenSCAD_User_Manual/Using_OpenSCAD_in_a_command_line_environment)),
with discovery memoized by executable content and `OPENSCADPATH`.
Restart workers when changing the renderer's surrounding runtime environment
or a launcher script's target without changing the launcher itself.
Use `GOEWS_GENERATOR_REVISION` for other inputs not covered by the scan,
such as system fonts, custom assets outside those trees,
or deployment-specific toolchain changes.
If fingerprint discovery fails, generation continues without disk caching
rather than risking an incorrectly identified artifact.

## Storage and concurrency

Cache hits return the stored STL bytes unchanged.
Concurrent identical requests share an in-flight task in each worker.
Workers reuse completed results via the same local directory.
Two workers that miss at the same time may each render the model.
Completed STL results are not retained in a separate in-memory LRU.
A disconnected client does not cancel a render shared by other callers.
Joblib manages entry writes. Failed renders are not cached.
Cache I/O and STL generation run outside the server event loop.

The server calls [`Memory.reduce_size(bytes_limit=...)`](https://github.com/joblib/joblib/blob/1.6.0/joblib/memory.py)
when opening the cache and after a miss.
Joblib uses filesystem access times to prefer recently accessed entries,
including across generation fingerprints.
Oversized results are returned but not stored.
The budget includes serialized results and per-entry metadata.
Concurrent writes can temporarily require additional disk space.
The zero-budget setting bypasses the cache without deleting old files.
To clear it manually, stop all workers before removing its private namespace.

## Diagnostics

The `openscad` logger reports cache lookups, result sizes, and render duration.
Enable INFO logging when inspecting cache effectiveness.
A cache hit guarantees byte identity;
a fresh render after eviction or invalidation is not a promise of identical
STL serialization across renderer or library versions.

## Tile-stack downloads

Tile-stack ZIPs are assembled on each download from the two generated STL artifacts.
Fixed member order, timestamps, permissions, and compression settings make unchanged
STL bytes produce identical ZIP bytes on the same compression runtime.
The member timestamp is intentionally `1980-01-01`, not the generation time.
This uses explicit [Python ZIP entry metadata](https://docs.python.org/3/library/zipfile.html#zipfile.ZipInfo)
rather than `writestr()`'s default current-time metadata.
Byte identity across different Python/zlib versions is not guaranteed.
