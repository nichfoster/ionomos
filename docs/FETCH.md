# Fetch: ask the instrument PC for files from anywhere

The raw files and search results are on the instrument PC; you are not. **Fetch** lets you ask for them from home:
you drop a small text file, a *request*, into your own synced folder (Dropbox, OneDrive, Google Drive for desktop:
any folder a sync app keeps the same on the PC and on your computer). Ionomos on the PC reads it, copies what it
names into the same synced folder, and writes a result beside it saying what was copied. The sync app brings the
copies to you.

Nothing new has to be installed on the PC: the sync app is already there or is the only addition, and Ionomos'
watcher (`ionomos run`) does the reading and copying in a thread of its own (`fetch`). Decision: D136. Code:
`ionomos/src/ionomos/fetch.py`.

## Automatic setup on Windows

Sign in to the desktop Dropbox app with the lab account. Right-click the installed Ionomos app and choose
**Run as administrator** under that same Windows account. On first use, check the proposed folders and
approve only if everyone who can write requests is allowed to see the data. No YAML edits are needed.

- Setup uses the saved Fetch folder, or creates `Ionomos-Fetch` beside the atlas hand-off. Otherwise it looks
  for one matching team folder, falling back to the root of a single Dropbox account. Multiple matches need
  an explicit `fetch.folder`. Check the destination shown, including who shares its parent.
- A new setup includes `paths.users_root` and proposes top-level folders on `D:` where a brief scan found
  raw files. A slow or disconnected archive may be missed. It never adds an entire drive. Custom source
  lists are kept. Anyone with request access can list names in those folders. New automatic setups use
  `raw_only: true` so only `.raw` files can be copied, including for direct paths. They limit each request
  to 25 GB and reserve 40 GB locally, keeping stricter limits.
- Setup checks local writes and space, saves a backup of existing settings before changing them and
  registers the limited sign-in task. A running watcher reloads settings without stopping a search.
  The installed watcher pauses Fetch if the watcher itself runs as administrator. Start it normally.
- The PC sends itself a unique `ping` request that lists and copies nothing. A successful test shows the
  local watcher answered. Check for an up-to-date `ionomos-requests\STATUS.txt` on the other computer
  to verify Dropbox sync. Ionomos cannot check cloud quota or repair account sign-in.
- Run as administrator again to repair missing folders or retry. Setup retries temporary failures twice,
  then shows the issue. Review any pre-existing requests before enabling. A failed watcher check can
  leave Fetch configured. Set `fetch.enabled: false` to turn it off. Decline setup to keep it off.

## Manual setup on the PC

1. Sign the sync app in on the PC with the account whose folder you will use, and let it sync that folder.
2. In `config.yaml` (the app's Save keeps the block; `ionomos init` writes it, off):

   ```yaml
   fetch:
     enabled: true
     folder: 'C:\Users\<account>\Dropbox\<your folder>'   # in single quotes; spaces are fine here
     sources: ['D:\', 'C:\Fragpipe_General']              # the folders a request may copy or list from
     max_gb: 200                                          # one request copies at most this much
     min_free_gb: 20                                      # nothing is copied that leaves the drive with less free
     poll_seconds: 30                                     # how often the folder is looked at (5 to 60)
   ```

   `sources: []` means `paths.users_root` only. Only what is inside a source can be copied or listed; nothing in a
   source is ever changed.
3. `ionomos fetch check` says whether the folder is there and writable, which folders requests may read, and how
   much space the drive has. Restart the watcher (`ionomos stop`, then the app's **Start**, or the next login).
4. Within `poll_seconds` the watcher makes, inside your folder:

   ```
   <fetch.folder>\
     ionomos-requests\      ← drop requests here
       HOW-TO.txt           ← this page, short (written once)
       STATUS.txt           ← when the PC last looked, what it may read, what it is doing (every 10 minutes)
       working\             ← the request being done, and its result so far
       done\                ← each finished request, time-stamped, with <request>.result.txt
       not-done\            ← requests that could not be done as written, with why
     ionomos-copies\
       <to: or the request's name>\   ← the copies
   ```

`STATUS.txt` is the way to know, from home, that the PC is listening: if its time is old, Ionomos is not running
there (or the PC or its sync app is off).

## A request

A request is a text file ending in `.txt`, `.yaml` or `.yml`. Write it anywhere, then drag it into
`ionomos-requests`. Two ways to write one, mixed freely:

```
copy:
  - D:\Sam\20261210_isoDTB_X
  - D:\Sam\QC\*.raw
to: december-runs
```

```
copy D:\Sam\20261210_isoDTB_X
D:\Sam\QC\hela_1.raw
list D:\Sam
```

| Line | What it does |
|---|---|
| `copy PATH`, or the path alone | a file; a folder, copied whole with its subfolders; or a pattern with `*` / `?` (every match; `**` goes into subfolders) |
| `list PATH` | what is in a folder on the PC, newest first, with dates and sizes, written into the result |
| `list` (alone) | the folders this PC lets requests read |
| `depth N` | how many levels a listing goes down: 1 (default) to 3 |
| `find NAME` | files and folders whose name holds `NAME` (without case), or matches a pattern such as `*_QC_*.raw`, anywhere in the sources; newest first, written into the result. At most 500 matches, 2 million names looked at or two minutes |
| `to NAME` | the folder under `ionomos-copies` the copies go into; default: the request's file name. `a/b` makes a subfolder |
| `only PATTERN` | of the folders and patterns copied, only files whose name matches (`*.raw`; several: `[*.raw, *.tsv]`) |
| `skip PATTERN` | ... and not these; a folder whose name matches is not gone into (`skip: [fragpipe, *.mzBIN]`) |
| `since WHEN` | ... and only files changed since then: `today`, `yesterday`, `12 hours`, `3 days`, `2 weeks`, or a date `2026-12-01` (`2026-12-01 14:30`), on the PC's clock. With `find`, only what changed since then |
| `# ...` | a note, ignored |

`only`, `skip` and `since` narrow what folders and patterns bring; a file named outright (`copy D:\Sam\x\a.raw`)
is copied as asked. This week's raw files of one person, without the search results:

```
copy D:\Sam
only *.raw
since 7 days
to sam-this-week
```

Not sure where a run is? Ask for it by name first, then copy what the result shows:

```
find isoDTB_X
```

A path may be in quotes (Explorer's **Copy as path** adds them; a phone's curly quotes work too). A folder lands as
`ionomos-copies\<to>\<folder name>\...`, a file as `ionomos-copies\<to>\<file name>`.

A request is understood whole or not done at all: an instruction it does not know (`delete:`, `move:`, `run:`), a
path outside the sources, a path that is not there, a copy that finds no file (after `only` / `skip` / `since`),
more than `max_gb`, too little space or two files that would land on one name, and **nothing** is copied; the request goes to `not-done\` with every reason in its result.

## What you get back

`done\<time>_<request>.result.txt` starts with one of

- `Ionomos fetch: DONE` - everything asked for is in `ionomos-copies`, copied or already there;
- `Ionomos fetch: DONE WITH PROBLEMS` - some files failed (a read error, a file that changed while it was copied),
  were not copied yet (see below) or a different file with the same name was already there; each is listed;
- `Ionomos fetch: CANCELLED` (in `done\`) - the request was deleted from `working\` while it ran (below);
- `Ionomos fetch: NOT DONE` (in `not-done\`) - nothing was copied, and why.

and lists every file: copied (with its size), already there, not yet, not copied and why, what `only` / `skip` /
`since` left out (a count), and the listing and `find` matches asked for. While a big request runs its result in
`working\` is rewritten every minute.

**Not yet.** A file changed in the last two minutes may still be being written: an instrument acquiring it, a copy
or FragPipe writing it. It is not copied; the result names it under `NOT YET`. Drop the request again once the run
is over and only it is copied.

**Checksums.** Beside the copies, `SHA256SUMS_<request>.txt` holds the SHA-256 of every file the request copied or
found already there, one line each, paths from that folder. On a Mac, once the sync app has downloaded everything:

```
cd ~/Dropbox/<your folder>/ionomos-copies/<to>
shasum -a 256 -c SHA256SUMS_<request>.txt
```

Every line should end in `OK`; one that does not is a file the sync app has not finished or damaged.

**To stop a request** that is running (the wrong folder, far too much), delete it from
`ionomos-requests\working\`. Copying stops after the file being copied; the result goes to `done\` and says
`CANCELLED` with how many files were not reached. What was copied stays.

**To try again**, drop the same request again: files already copied are found to be the same and are not copied
twice, so only what failed or is new is copied.

## What it never does

- **Nothing in a request is run.** A request is read as data: `copy`, `list`, `find`, `to`, `depth`, `only`,
  `skip` and `since`, nothing else.
- **Nothing on the PC is changed.** Sources are only read; nothing is moved or deleted. The only files Ionomos
  writes are in your synced folder.
- **Nothing is overwritten.** A file already in `ionomos-copies` with the same content (SHA-256) is kept as it
  is; one with a different content is left and named in the result. Ask with another `to:` to get both.
- **No half files.** Each copy is written as `<name>.partial`, read back and compared with the original
  (SHA-256), and only then given its name, keeping the original's modification time. A file that changes while it
  is copied (still being acquired) is not given its name and is listed as failed.
- **Only the sources.** A path outside `fetch.sources` (or `paths.users_root`), or `..` that leads out of one, is
  refused. Links and junctions inside a folder are not followed. The synced folder itself is never copied into
  itself, and the atlas drive sweep (ATLAS.md) never searches it.

Whoever can write into `ionomos-requests` can ask for a copy of anything in the sources, into that same synced
folder. Keep the folder yours (not shared with people who should not see the data), and keep `fetch.sources` to
the folders you want reachable. SECURITY_NOTES.md has the threat model.

## Limits and good to know

- The sync app has to upload what was copied, and your computer has to download it: a 20 GB run takes as long as
  your connection needs for 20 GB. The sync account needs the space.
- One request at a time, in the order they arrived; the PC's searches go on meanwhile (the copy has its own
  thread). A request arriving while Ionomos is stopped is done when it starts.
- If Ionomos stops in the middle of a request, the request stays in `working\` and is finished at the next start.
- `ionomos fetch try REQUEST` reads a request on the PC and says what it would copy, copying nothing;
  `ionomos fetch once` does the waiting requests now, as the watcher would.
- A request is read once it is complete: ten seconds after it was written, so a request typed straight into the
  folder on the PC is not read half way.
- Limits: 100,000 files a request, 5,000 lines a listing, 500 `find` matches (or 2 million names looked at, or
  two minutes, whichever comes first).
