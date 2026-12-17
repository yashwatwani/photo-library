#!/bin/zsh
# Index the library: scan, dates, thumbnails, AI tags, faces, eyes, duplicates, review piles, questions.
# Usage: ./run_index.sh [sub-folder ...]   (default: the whole library). Safe to re-run: stages skip done work.
# Settings come from local.env. Optional CPU_LOCK / GPU_LOCK: a command prefix that queues heavy jobs
# (e.g. a lock script) so indexing doesn't fight other heavy work on the machine.
cd "$(dirname "$0")"
[[ -f local.env ]] && { set -a; source ./local.env; set +a }
CPU=(${=CPU_LOCK:-}); GPU=(${=GPU_LOCK:-})
PY=.venv/bin/python
roots=(); for r in "$@"; do roots+=(--root "$r"); done
set -e
$PY indexer.py $roots --stages scan,meta,wa_dates            # file info, dates, places
$CPU $PY indexer.py --stages thumbs                         # thumbnails, sharpness, hashes
$GPU $PY indexer.py --stages clip                           # CLIP tags + search
$CPU $PY indexer.py --stages faces                          # face detection + embeddings
if [[ -x .venv-eyes/bin/python ]]; then
  $CPU .venv-eyes/bin/python eyes.py                        # eyes open / facing camera (optional, MediaPipe)
fi
$PY indexer.py --stages cluster,neighbours,groups,questions,chats
echo "INDEX DONE $(date)"
