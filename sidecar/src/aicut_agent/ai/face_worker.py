"""Face detection, face embeddings and clustering, run in the local Python that has OpenCV and numpy (the Whisper one).

Usage: python face_worker.py request.json  ->  writes the JSON result to request["output"].

Commands:
  scan:  {"frames": dir of <ms>.jpg frames, "detector": YuNet .onnx, "recognizer": SFace .onnx, "crops": dir for face crops}
         -> {"frames": n, "faces": n, "clusters": [{"id": "F01", "n": 37, "centroid": [128 floats],
             "members": [[t, x, y, w, h, size]] (box as fractions of the frame), "crops": [paths], "sheet": path}]}
  embed: {"images": [{"key", "path"}], "detector", "recognizer"} -> {"refs": [{"key", "emb"}]} (portraits of the cast)

Models: YuNet (face_detection_yunet_2023mar.onnx) and SFace (face_recognition_sface_2021dec.onnx) from opencv_zoo.
The faces are aligned on their five landmarks to the 112x112 template SFace was trained with, so the embedding does not
need cv2.FaceRecognizerSF (OpenCV 5's new graph engine cannot read the SFace file; the classic one and onnxruntime can).
"""

from __future__ import annotations

import json
import os
import sys

TEMPLATE = [[38.2946, 51.6963], [73.5318, 51.5014], [56.0252, 71.7366], [41.5493, 92.3655], [70.7299, 92.2041]]
MIN_SCORE = 0.8      # detector confidence
MIN_FACE = 36        # px (shorter side of the box) for a face to be embedded at all
SEED_FACE = 56       # px for a face to start a cluster of its own (small faces only join one)
JOIN = 0.40          # cosine with a cluster centroid to join it (SFace's own threshold for "same person" is 0.363)
MERGE = 0.65         # cosine between two centroids to merge the clusters (two different people reached 0.61)
MIN_MEMBERS = 3      # smaller clusters are noise (a face seen once, a poster on a wall)
CROPS = 4


def imread(path):
    """cv2.imread that also opens a path with Chinese (non-ASCII) characters: OpenCV on Windows cannot, and answers None."""
    import cv2
    import numpy as np

    try:
        data = np.fromfile(path, dtype=np.uint8)
    except OSError:
        return None
    return cv2.imdecode(data, cv2.IMREAD_COLOR) if data.size else None


def imwrite(path, img, params=None):
    """cv2.imwrite that also writes to a path with non-ASCII characters (OpenCV answers False and writes nothing: a
    series folder called 再婚皇后 left every face crop unwritten). True when the file was written."""
    import cv2

    ok, buf = cv2.imencode(os.path.splitext(path)[1] or ".jpg", img, params or [])
    if not ok:
        return False
    try:
        buf.tofile(path)
    except OSError:
        return False
    return True


def _embedder(path):
    import cv2
    import numpy as np

    try:
        net = cv2.dnn.readNet(path, "", "", engine=cv2.dnn.ENGINE_CLASSIC)   # OpenCV 5
    except (AttributeError, TypeError, cv2.error):
        try:
            net = cv2.dnn.readNetFromONNX(path)                               # OpenCV 4
        except cv2.error:
            net = None
    if net is not None:
        def run(face):
            net.setInput(cv2.dnn.blobFromImage(face, 1.0, (112, 112), (0, 0, 0), True, False))
            return np.asarray(net.forward()).reshape(-1)
        return run
    import onnxruntime as ort

    sess = ort.InferenceSession(path, providers=["CPUExecutionProvider"])
    name = sess.get_inputs()[0].name

    def run_ort(face):
        blob = cv2.dnn.blobFromImage(face, 1.0, (112, 112), (0, 0, 0), True, False).astype("float32")
        return np.asarray(sess.run(None, {name: blob})[0]).reshape(-1)
    return run_ort


def _align(img, face):
    import cv2
    import numpy as np

    src = np.array(face[4:14], dtype=np.float32).reshape(5, 2)
    m, _ = cv2.estimateAffinePartial2D(src, np.array(TEMPLATE, dtype=np.float32), method=cv2.LMEDS)
    if m is None:
        return None
    return cv2.warpAffine(img, m, (112, 112), borderMode=cv2.BORDER_REPLICATE)


def _faces(det, img):
    h, w = img.shape[:2]
    det.setInputSize((w, h))
    _, found = det.detect(img)
    return [] if found is None else [f for f in found if f[14] >= MIN_SCORE and min(f[2], f[3]) >= MIN_FACE]


def cluster(embs, sizes):
    """Greedy clustering of L2-normalised embeddings, the biggest faces first (they give the cleanest centroids), then
    clusters whose centroids are close are merged. -> label per face (-1 = none), list of member index lists."""
    import numpy as np

    order = sorted(range(len(embs)), key=lambda i: -sizes[i])
    sums, members = [], []
    label = [-1] * len(embs)
    for i in order:
        e = embs[i]
        best, best_sim = -1, -1.0
        if sums:
            cents = np.array(sums)
            cents = cents / np.linalg.norm(cents, axis=1, keepdims=True)
            sims = cents @ e
            best = int(np.argmax(sims))
            best_sim = float(sims[best])
        if best >= 0 and best_sim >= JOIN:
            sums[best] = sums[best] + e
            members[best].append(i)
            label[i] = best
        elif sizes[i] >= SEED_FACE:
            sums.append(e.copy())
            members.append([i])
            label[i] = len(sums) - 1
    merged = True
    while merged and len(sums) > 1:
        merged = False
        cents = np.array(sums)
        cents = cents / np.linalg.norm(cents, axis=1, keepdims=True)
        sim = cents @ cents.T
        np.fill_diagonal(sim, -1)
        a, b = np.unravel_index(int(np.argmax(sim)), sim.shape)
        if sim[a, b] >= MERGE:
            a, b = min(a, b), max(a, b)
            sums[a] = sums[a] + sums[b]
            members[a] += members[b]
            del sums[b], members[b]
            merged = True
    return [m for m in members if len(m) >= MIN_MEMBERS]


def scan(req):
    import cv2
    import numpy as np

    det = cv2.FaceDetectorYN.create(req["detector"], "", (320, 320), MIN_SCORE, 0.3, 5000)
    embed = _embedder(req["recognizer"])
    frames = sorted((f for f in os.listdir(req["frames"]) if f.lower().endswith(".jpg")), key=lambda f: int(f.split(".")[0]))
    rows, embs, sizes = [], [], []
    for f in frames:
        t = int(f.split(".")[0]) / 1000.0
        img = imread(os.path.join(req["frames"], f))
        if img is None:
            continue
        h, w = img.shape[:2]
        for face in _faces(det, img):
            al = _align(img, face)
            if al is None:
                continue
            e = embed(al)
            n = float(np.linalg.norm(e))
            if n <= 0:
                continue
            x, y, fw, fh = (float(v) for v in face[:4])
            rows.append({"t": t, "file": f, "box": [x, y, fw, fh], "frame": [w, h]})
            embs.append(e / n)
            sizes.append(min(fw, fh))
    groups = cluster(embs, sizes) if embs else []
    groups.sort(key=len, reverse=True)
    os.makedirs(req["crops"], exist_ok=True)
    out = []
    for k, idx in enumerate(groups):
        cid = f"F{k + 1:02d}"
        cent = np.sum([embs[i] for i in idx], axis=0)
        cent = cent / np.linalg.norm(cent)
        best = sorted(idx, key=lambda i: -(sizes[i] * float(embs[i] @ cent)))[:CROPS]
        crops = []
        for j, i in enumerate(best):
            r = rows[i]
            img = imread(os.path.join(req["frames"], r["file"]))
            if img is None:
                continue
            x, y, fw, fh = r["box"]
            m = 0.45 * max(fw, fh)
            x0, y0 = max(0, int(x - m)), max(0, int(y - m))
            x1, y1 = min(img.shape[1], int(x + fw + m)), min(img.shape[0], int(y + fh + m))
            crop = cv2.resize(img[y0:y1, x0:x1], (160, 160))
            p = os.path.join(req["crops"], f"{cid}_{j + 1}.jpg")
            if imwrite(p, crop, [cv2.IMWRITE_JPEG_QUALITY, 88]):
                crops.append(p)
        sheet = None
        tiles = [t for t in (imread(p) for p in crops) if t is not None]
        if tiles:
            sheet = os.path.join(req["crops"], f"{cid}.jpg")
            if not imwrite(sheet, np.hstack(tiles), [cv2.IMWRITE_JPEG_QUALITY, 85]):
                sheet = None
        members = sorted(([round(rows[i]["t"], 2)] + [round(v / s, 4) for v, s in zip(rows[i]["box"], rows[i]["frame"] * 2)]
                          + [round(sizes[i], 1)] for i in idx), key=lambda m: m[0])
        out.append({"id": cid, "n": len(idx), "centroid": [round(float(v), 5) for v in cent], "members": members,
                    "crops": crops, "sheet": sheet})
    return {"frames": len(frames), "faces": len(rows), "clusters": out}


def embed(req):
    """The largest face of each portrait image -> {"refs": [{"key", "emb"}]} (portraits without a face are left out)."""
    import cv2
    import numpy as np

    det = cv2.FaceDetectorYN.create(req["detector"], "", (320, 320), MIN_SCORE, 0.3, 5000)
    embed_one = _embedder(req["recognizer"])
    refs = []
    for ref in req.get("images") or []:
        img = imread(ref["path"])
        if img is None:
            continue
        scale = 960.0 / max(img.shape[:2])
        if scale < 1:
            img = cv2.resize(img, None, fx=scale, fy=scale)
        found = _faces(det, img)
        if not found:
            continue
        face = max(found, key=lambda f: f[2] * f[3])
        al = _align(img, face)
        if al is None:
            continue
        e = embed_one(al)
        refs.append({"key": ref["key"], "emb": [round(float(v), 5) for v in e / np.linalg.norm(e)]})
    return {"refs": refs}


def main():
    req = json.loads(open(sys.argv[1], encoding="utf-8").read())
    try:
        result = {"scan": scan, "embed": embed}[req["command"]](req)
        result["ok"] = True
    except Exception as e:  # noqa: BLE001 - reported to the caller
        import traceback
        result = {"ok": False, "error": f"{type(e).__name__}: {e}", "trace": traceback.format_exc()[-1500:]}
    with open(req["output"], "w", encoding="utf-8") as fh:
        json.dump(result, fh)


if __name__ == "__main__":
    main()
