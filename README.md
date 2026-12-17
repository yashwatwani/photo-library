# Photo Library

A free, private photo and video organiser that runs entirely on your own computer.
Point it at a folder of photos and videos (phone exports, WhatsApp media, a photographer's album, old backups)
and it sorts, tags and cleans them up with local AI models. No cloud, no account, no API keys, no tokens:
just open-source models and code.

## What it does

- **Search by anything:** "beach at sunset", "birthday cake", "red saree", a person's name, a place or a year
  (CLIP image search, runs locally).
- **Dates and places:** reads camera dates and GPS, looks places up offline, and can take real dates for WhatsApp
  media from an iPhone backup. Photos with no date get one from their neighbours.
- **Faces and people:** finds faces, groups the same person together, and asks you who they are.
- **Duplicates, keeping the best:** groups near-identical shots and stars the best one. With people in the photo,
  "everyone's eyes open and facing the camera" counts most, then sharpness, resolution, and whether it is the
  original rather than a WhatsApp copy. Byte-identical copies go to the Trash automatically (with Undo).
- **Review piles you decide on:** duplicates, blurry, no people, junk (screenshots, memes, good-morning forwards,
  documents, accidental pocket shots). Tick many at once, or keep/delete a whole pile. Nothing is deleted
  without you; deletes go to the system Trash and every action can be undone.
- **Albums made for you:** Documents & IDs, Screenshots, WhatsApp forwards, Selfies, Group photos, Videos,
  Blurry, No date.
- **Questions:** the app asks you about people, places and events it isn't sure of, so the library gets
  better as you answer.
- **Photos tab:** sort by date, event, place, people or size; filter by type, source, year, month, event,
  place and person. Works on your phone too, over your Wi-Fi.

## Models (all free, all local)

| Job | Model | License |
|---|---|---|
| Search, scene tags, junk detection | [CLIP ViT-B/32 (LAION-2B)](https://huggingface.co/laion/CLIP-ViT-B-32-laion2B-s34B-b79K) | MIT |
| Face detection | [YuNet](https://github.com/opencv/opencv_zoo/tree/main/models/face_detection_yunet) (OpenCV) | MIT |
| Face recognition | [SFace](https://github.com/opencv/opencv_zoo/tree/main/models/face_recognition_sface) (OpenCV) | Apache 2.0 |
| Eyes open / facing camera | [MediaPipe Face Landmarker](https://ai.google.dev/edge/mediapipe/solutions/vision/face_landmarker) | Apache 2.0 |
| Places | [reverse_geocoder](https://github.com/thampiman/reverse-geocoder) (offline GeoNames) | LGPL 2.1 |

## Install (macOS or Linux)

You need Python 3.10+, `ffmpeg` (for video thumbnails) and about 1.5 GB of disk for the environment and models.

```bash
git clone https://github.com/yashwatwani/photo-library.git
cd photo-library
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
./download_models.sh
cp local.env.example local.env   # then set PHOTOLIB to your photos folder
```

Optional eyes check (needs Python 3.12 or older for MediaPipe):

```bash
python3.12 -m venv .venv-eyes && .venv-eyes/bin/pip install -r requirements-eyes.txt
```

## Use

```bash
./run_index.sh   # first run takes a while; later runs only process new files
./run.sh         # then open http://localhost:4810
```

Put your photos in sub-folders of `PHOTOLIB` (for example `events/2024-05 Goa trip/`, `whatsapp/<chat name>/`).
Each folder becomes an event. The index lives in `PHOTOLIB/.library/` and never leaves your computer.

**On your phone:** `run.sh` prints a link with a `?t=` token; open it on a phone on the same Wi-Fi.
Requests from the computer itself need no token; everything else does.

## Layout

| File | What it is |
|---|---|
| `indexer.py` | All indexing stages: scan, dates, places, thumbnails, CLIP, faces, clusters, duplicates, review piles, questions |
| `eyes.py` | Optional eyes-open / facing-camera check (MediaPipe) |
| `server.py` | FastAPI app and JSON API |
| `static/` | The web app (plain JavaScript, no build step) |
| `schema.sql` | SQLite schema |
| `devfake.py` | Builds a small fake library for testing |

## License

MIT. The models keep their own licenses (above).
