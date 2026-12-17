-- Photo library index. DB lives at <LIB>/.library/library.db ; LIB = $PHOTOLIB (default ~/photo-library)
-- Paths are relative to LIB. Thumbs/crops are relative to <LIB>/.library/.
CREATE TABLE IF NOT EXISTS items (
  id INTEGER PRIMARY KEY,
  path TEXT UNIQUE NOT NULL,          -- e.g. events/2024-05 Goa trip/Day 1/IMG_2695.jpg
  kind TEXT NOT NULL,                 -- photo | video
  source TEXT,                        -- iphone | whatsapp | telegram | album | other
  event TEXT,                         -- folder under events/ or whatsapp/<chat>; e.g. "2024-05 Goa trip/Day 1"
  taken_at TEXT,                      -- ISO local time (IST) or NULL
  date_src TEXT,                      -- exif | filename | neighbour | user | file
  lat REAL, lon REAL,
  place TEXT,                         -- human label (offline geocode or user answer)
  place_src TEXT,                     -- gps | neighbour | user
  width INTEGER, height INTEGER, bytes INTEGER, duration REAL,
  md5 TEXT, phash TEXT,
  sharp REAL,                         -- higher = sharper (normalised 0..1 within library)
  n_faces INTEGER DEFAULT 0,
  has_person INTEGER DEFAULT 0,       -- any person visible (CLIP) even without detectable face
  scene TEXT,                         -- JSON list of top tags e.g. ["stage","dancing","night"]
  caption TEXT,                       -- optional free text
  junk TEXT,                          -- NULL or label: screenshot|meme|document|greeting|accidental|sticker
  junk_score REAL,
  dup_group INTEGER,                  -- dup_groups.id or NULL
  is_best INTEGER DEFAULT 0,          -- suggested best of its dup group
  status TEXT DEFAULT 'keep',         -- keep | review | trashed
  review_reason TEXT,                 -- dup | blurry_only | no_people | junk  (when status='review' or suggested)
  reviewed INTEGER DEFAULT 0,         -- 1 once the user decided
  thumb TEXT                          -- thumbs/<id>.jpg (max 512px)
);
CREATE TABLE IF NOT EXISTS dup_groups (id INTEGER PRIMARY KEY, kind TEXT, confident INTEGER, resolved INTEGER DEFAULT 0);
CREATE TABLE IF NOT EXISTS people (id INTEGER PRIMARY KEY, name TEXT UNIQUE, cover_face INTEGER);
CREATE TABLE IF NOT EXISTS faces (
  id INTEGER PRIMARY KEY, item_id INTEGER NOT NULL,
  x REAL, y REAL, w REAL, h REAL,     -- fractions of image width/height
  score REAL, cluster INTEGER, person_id INTEGER, confirmed INTEGER DEFAULT 0,
  crop TEXT                           -- faces/<id>.jpg (160px)
);
CREATE TABLE IF NOT EXISTS questions (
  id INTEGER PRIMARY KEY,
  kind TEXT,                          -- who | where | what | when | same_person
  ref TEXT,                           -- cluster id / place group key / event key / item id
  payload TEXT,                       -- JSON: {"items":[ids], "faces":[ids], "count":n, "guess":"...", "person_id":n, ...}
  priority REAL,                      -- higher first (number of items affected)
  answer TEXT, answered_at TEXT, skipped INTEGER DEFAULT 0
);
CREATE TABLE IF NOT EXISTS log (id INTEGER PRIMARY KEY, ts TEXT, action TEXT, item_id INTEGER, data TEXT, undone INTEGER DEFAULT 0);
CREATE INDEX IF NOT EXISTS ix_items_event ON items(event);
CREATE INDEX IF NOT EXISTS ix_items_status ON items(status);
CREATE INDEX IF NOT EXISTS ix_faces_item ON faces(item_id);
CREATE INDEX IF NOT EXISTS ix_faces_cluster ON faces(cluster);
-- CLIP image embeddings: <LIB>/.library/clip.npy (float16, L2-normalised, 512-d) + clip_ids.npy (item ids, same order)
-- CLIP model: HF "laion/CLIP-ViT-B-32-laion2B-s34B-b79K" (already in ~/.cache/huggingface), transformers CLIPModel/CLIPProcessor

CREATE INDEX IF NOT EXISTS ix_items_review ON items(status, review_reason, reviewed);
CREATE INDEX IF NOT EXISTS ix_items_dup ON items(dup_group);
CREATE INDEX IF NOT EXISTS ix_items_kind ON items(kind, status);
