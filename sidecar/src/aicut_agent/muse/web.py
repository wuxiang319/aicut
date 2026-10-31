"""Muse (muse.ai) web automation: send prompts, collect the generated videos / images.

Vendored from the muse-video-orchestrator skill (scripts/muse_generator.py) and adapted for
the AICut sidecar: no CLI, no stdout changes, no stitching (AICut puts the clips on the
timeline), a cancel flag, a progress callback, ffprobe from AICut's ffmpeg and a configurable
browser profile (shared with the skill: same thread, same manifest rules).

How a generated video is matched to its prompt
-----------------------------------------------
Muse is a single long chat thread. Every run re-opens the same thread, so old videos are
already on the page. Video elements are lazy: Muse only mounts a <video> while its message
is near the viewport, and its blob URL changes on every mount. The script reads the message
rows ([data-message-item]): for each scene it finds the last user message containing that
scene's prompt (the "anchor") and takes the first assistant media message after it that is
not already assigned to another scene (by Muse message id, video file name and file hash).

Token-safety rules
------------------
- A prompt that is already in the thread is never sent again; its video is recovered.
- A scene marked "sent" in the manifest whose anchor cannot be found is NOT re-sent
  automatically (force_resend does that explicitly).
- Prompts are sent strictly one at a time.
- dry_run reports what would be sent / recovered without sending.
"""

from __future__ import annotations

import base64
import hashlib
import json
import re
import shutil
import subprocess
import time
import logging
import threading
import urllib.request
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

PROFILE_DIR = Path.home() / ".muse_ai_profile"
FFPROBE = "ffprobe"
_LOG = logging.getLogger("aicut.muse")
# set by the caller: progress lines and a cancel flag (checked while waiting)
ON_LOG = None  # callable(str) | None
CANCEL = threading.Event()


class Cancelled(Exception):
    pass


def _wait(page, ms: int) -> None:
    """page.wait_for_timeout in small steps, so a cancel is noticed quickly."""
    left = ms
    while left > 0:
        if CANCEL.is_set():
            raise Cancelled()
        step = min(500, left)
        page.wait_for_timeout(step)
        left -= step
    if CANCEL.is_set():
        raise Cancelled()
MUSE_URL = "https://muse.ai/"
TEXTAREA_SELECTOR = "textarea[placeholder='Message'], textarea[aria-label='Message']"
SEND_BUTTON_SELECTOR = "button[aria-label='Send']"
MANIFEST_NAME = "manifest.json"

FILE_INPUT_SELECTOR = "input[type=file]"

NEEDLE_MIN_LEN = 80
MIN_CLIP_BYTES = 50_000
MIN_IMAGE_BYTES = 20_000

VIDEO_INTENT_KEYWORDS = ["生成视频", "生成一段", "制作视频", "秒视频", "秒的视频", "generate video"]
IMAGE_INTENT_KEYWORDS = ["生成一张", "生成图片", "generate an image", "generate image"]
IMAGE_EXTS = {b"\x89PNG": ".png", b"\xff\xd8\xff": ".jpg", b"RIFF": ".webp"}

# Muse DOM facts (verified read-only against the live site, 2026-10-29):
# - every chat message is a [data-message-item] row with data-message-role
#   ("user" / "assistant") and a stable data-message-id
# - media replies carry data-message-has-presentation; the <video> inside is
#   only mounted while the row is near the viewport (lazy), and its blob URL
#   changes on every mount -> never key anything on the blob URL
# - the open button is labelled "Open animated video <file>.mp4"

# One entry per message row, in thread order.
ROWS_JS = r"""
(needles) => {
  const norm = (s) => (s || '').replace(/\s+/g, '');
  return [...document.querySelectorAll('[data-message-item]')].map((el, i) => {
    const role = el.getAttribute('data-message-role') || '';
    const hits = [];
    if (role === 'user') {
      const t = norm(el.textContent);
      needles.forEach((n, k) => { if (t.includes(n)) hits.push(k); });
    }
    const failed = [...el.querySelectorAll('[aria-label]')].some(b =>
      /not found|unavailable|could not (generate|create)|failed to generate/i.test(b.getAttribute('aria-label') || ''));
    return {
      i,
      id: el.getAttribute('data-message-id') || '',
      role,
      media: el.hasAttribute('data-message-has-presentation'),
      failed: role === 'assistant' && failed,
      hits,
    };
  });
}
"""

# Scroll a media row into view so Muse mounts its <video>, then describe it.
MOUNT_JS = r"""
([i, id]) => {
  const el = document.querySelectorAll('[data-message-item]')[i];
  if (!el || (el.getAttribute('data-message-id') || '') !== id) return { missing: true };
  el.scrollIntoView({ block: 'center' });
  const v = el.querySelector('video:not([data-hatch-media-owner="avatar-layer"])');
  const btn = el.querySelector('[aria-label^="Open animated video"]');
  // largest loaded image in the row (for image replies; video rows also
  // contain a poster <img>, callers must check isVideo)
  let best = null;
  for (const im of el.querySelectorAll('img')) {
    const w = im.naturalWidth || 0, h = im.naturalHeight || 0;
    if (!im.complete || w < 128 || h < 128) continue;
    if (!best || w * h > best.w * best.h) best = { src: im.currentSrc || im.src, w, h };
  }
  const anyOpen = el.querySelector('[aria-label^="Open"]');
  return {
    src: v ? (v.currentSrc || v.getAttribute('src') || '') : '',
    duration: v && isFinite(v.duration) ? v.duration : null,
    label: btn ? btn.getAttribute('aria-label').replace(/^Open animated video\s*/, '') : '',
    isVideo: !!v || !!btn,
    hasImage: !!el.querySelector('img'),
    image: best,
    openLabel: anyOpen ? anyOpen.getAttribute('aria-label') : '',
  };
}
"""

BLOB_FETCH_JS = """async (blobUrl) => {
    const resp = await fetch(blobUrl);
    const blob = await resp.blob();
    return new Promise((resolve, reject) => {
        const reader = new FileReader();
        reader.onloadend = () => {
            const result = reader.result;
            resolve(result.includes(',') ? result.split(',')[1] : result);
        };
        reader.onerror = reject;
        reader.readAsDataURL(blob);
    });
}"""


# --------------------------------------------------------------------------
# helpers
# --------------------------------------------------------------------------


def log(msg: str) -> None:
    _LOG.info("%s", msg)
    if ON_LOG:
        try:
            ON_LOG(msg)
        except Exception:  # noqa: BLE001 - progress display only
            pass


def now_iso() -> str:
    return datetime.now().isoformat(timespec="seconds")


def sha256_text(s: str) -> str:
    return hashlib.sha256(s.encode("utf-8")).hexdigest()


def sha256_file(p: Path) -> str:
    h = hashlib.sha256()
    with open(p, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def normalize(s: str) -> str:
    return re.sub(r"\s+", "", s)


def build_message(prompt: str, duration: int, kind: str = "video") -> str:
    """The exact text typed into Muse for a scene."""
    clean = prompt.strip()
    if kind == "image":
        if not any(kw in clean for kw in IMAGE_INTENT_KEYWORDS):
            clean = f"生成一张静态图片（只要一张图片，不要视频）：{clean}"
        return clean
    if not any(kw in clean for kw in VIDEO_INTENT_KEYWORDS):
        clean = f"生成一段{duration}秒的视频：{clean}"
    return clean


def image_ext(data: bytes) -> str | None:
    for magic, ext in IMAGE_EXTS.items():
        if data.startswith(magic):
            if ext == ".webp" and data[8:12] != b"WEBP":
                continue
            return ext
    return None


def build_needles(prompts: list[str]) -> list[str]:
    """Pick, for each prompt, a whitespace-free prefix long enough to be
    unique among all prompts of this run. Prefixes (not middle windows) are
    used because Muse may visually truncate long user messages, and a long
    prefix also distinguishes near-identical rewrites of the same scene."""
    normed = [normalize(p) for p in prompts]
    needles = []
    for i, p in enumerate(normed):
        length = min(len(p), NEEDLE_MIN_LEN)
        while length < len(p) and any(
            j != i and normed[j].startswith(p[:length]) for j in range(len(normed))
        ):
            length += 10
        needles.append(p[: min(length, len(p))])
    dupes = {n for n in needles if needles.count(n) > 1}
    if dupes:
        raise ValueError(
            "Two or more scenes have identical prompts; each scene prompt must be unique."
        )
    return needles


def probe_duration(p: Path) -> float | None:
    if not shutil.which(FFPROBE) and not Path(FFPROBE).exists():
        return None
    try:
        out = subprocess.run(
            [FFPROBE, "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", str(p)],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            check=True,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        ).stdout.decode().strip()
        return float(out)
    except Exception:
        return None


# --------------------------------------------------------------------------
# manifest
# --------------------------------------------------------------------------


def load_manifest(work_dir: Path) -> dict[str, Any]:
    path = work_dir / MANIFEST_NAME
    if path.exists():
        try:
            with open(path, "r", encoding="utf-8") as f:
                data = json.load(f)
            if isinstance(data, dict) and isinstance(data.get("scenes"), dict):
                return data
        except Exception as e:
            log(f"Warning: manifest unreadable ({e}); starting a fresh one.")
    return {"version": 2, "scenes": {}}


def save_manifest(work_dir: Path, manifest: dict[str, Any]) -> None:
    path = work_dir / MANIFEST_NAME
    tmp = path.with_suffix(".json.tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(manifest, f, indent=2, ensure_ascii=False)
    tmp.replace(path)


# --------------------------------------------------------------------------
# browser session
# --------------------------------------------------------------------------


class MuseSession:
    def __init__(self, headless: bool):
        from playwright.sync_api import sync_playwright

        self._pw = sync_playwright().start()
        try:
            self.context = self._pw.chromium.launch_persistent_context(
                user_data_dir=str(PROFILE_DIR),
                headless=headless,
                viewport={"width": 1280, "height": 800},
                args=["--no-first-run", "--no-default-browser-check"],
            )
        except Exception:
            self._pw.stop()
            raise
        self.page = self.context.pages[0] if self.context.pages else self.context.new_page()

    def open(self) -> bool:
        self.page.goto(MUSE_URL, timeout=60000)
        try:
            self.page.wait_for_selector(TEXTAREA_SELECTOR, timeout=45000)
        except Exception:
            log("Error: chat input not found. Session may have expired; log in again (AI > Muse > 登录 Muse).")
            return False
        # give the thread time to render / lazy-load existing messages and media
        _wait(self.page, 8000)
        return True

    def rows(self, needles: list[str]) -> list[dict[str, Any]]:
        return self.page.evaluate(ROWS_JS, needles)

    def mount(self, row: dict[str, Any], kind: str = "video", wait_ms: int = 12000) -> dict[str, Any]:
        """Scroll a media row into view until its media is mounted."""
        deadline = time.time() + wait_ms / 1000
        info: dict[str, Any] = {}
        while True:
            info = self.page.evaluate(MOUNT_JS, [row["i"], row["id"]])
            if info.get("missing"):
                return info
            if kind == "video" and info.get("src") and info.get("duration"):
                return info
            if kind == "image" and (info.get("isVideo") or info.get("image")):
                return info
            if time.time() >= deadline:
                return info
            _wait(self.page, 800)

    COMPOSER_JS = r"""
    () => {
      const ta = document.querySelector("textarea[aria-label='Message'], textarea[placeholder='Message']");
      if (!ta) return { imgs: 0, removes: 0 };
      let box = ta; for (let k = 0; k < 6 && box.parentElement; k++) box = box.parentElement;
      const imgs = [...box.querySelectorAll('img')].filter(i => i.complete && i.naturalWidth > 0).length;
      const removes = [...box.querySelectorAll('[aria-label]')].filter(
        b => /remove|delete|删除|移除/i.test(b.getAttribute('aria-label') || '')).length;
      return { imgs, removes };
    }
    """

    def composer_attachments(self) -> int:
        st = self.page.evaluate(self.COMPOSER_JS)
        return max(st.get("imgs", 0), st.get("removes", 0))

    def attach(self, refs: list[Path]) -> None:
        """Attach reference files and VERIFY they show up in the composer.
        Raises (before anything is sent) if they do not."""
        fi = self.page.query_selector(FILE_INPUT_SELECTOR)
        if not fi:
            raise RuntimeError("Muse file input (Attach file) not found.")
        before = self.composer_attachments()
        fi.set_input_files([str(p) for p in refs])
        deadline = time.time() + 90
        _wait(self.page, 3000)
        while time.time() < deadline:
            btn = self.page.query_selector(SEND_BUTTON_SELECTOR)
            busy = self.page.query_selector("[role=progressbar], [aria-busy=true]")
            got = self.composer_attachments() - before
            if got >= len(refs) and btn and btn.is_enabled() and not busy:
                log(f"Attached {got} reference file(s).")
                _wait(self.page, 1500)
                return
            _wait(self.page, 1000)
        raise RuntimeError(
            f"Reference images did not appear in the Muse composer "
            f"(expected {len(refs)}, saw {self.composer_attachments() - before}). Nothing was sent."
        )

    USER_ROW_IMGS_JS = r"""
    async (i) => { const el = document.querySelectorAll('[data-message-item]')[i];
             if (!el) return -1;
             el.scrollIntoView({ block: 'center' });
             for (let k = 0; k < 10 && el.querySelectorAll('img').length === 0; k++)
               await new Promise(r => setTimeout(r, 500));
             return el.querySelectorAll('img').length; }
    """

    def send(self, message: str, refs: list[Path] | None = None) -> None:
        textarea = self.page.wait_for_selector(TEXTAREA_SELECTOR, timeout=20000)
        if refs:
            self.attach(refs)
        textarea.fill(message)
        _wait(self.page, 500)
        btn = self.page.query_selector(SEND_BUTTON_SELECTOR)
        if btn:
            deadline = time.time() + 60
            while not btn.is_enabled() and time.time() < deadline:
                _wait(self.page, 1000)
            btn.click()
        else:
            textarea.press("Enter")

    def download(self, src: str) -> bytes | None:
        try:
            if src.startswith("blob:"):
                return base64.b64decode(self.page.evaluate(BLOB_FETCH_JS, src))
            resp = self.page.request.get(src, timeout=120000)
            if resp.status == 200:
                return resp.body()
            log(f"Download HTTP {resp.status}; retrying with urllib.")
            with urllib.request.urlopen(src, timeout=120) as r:
                return r.read()
        except Exception as e:
            log(f"Download failed: {e}")
            return None

    def close(self) -> None:
        try:
            self.context.close()
        finally:
            self._pw.stop()


# --------------------------------------------------------------------------
# per-scene logic
# --------------------------------------------------------------------------


class Used:
    """Media already assigned to a scene (by Muse message id, file name, hash)."""

    def __init__(self) -> None:
        self.ids: set[str] = set()
        self.labels: set[str] = set()
        self.hashes: dict[str, int] = {}

    def add(self, scene: int, msg_id: str = "", label: str = "", file_sha: str = "") -> None:
        if msg_id:
            self.ids.add(msg_id)
        if label:
            self.labels.add(label)
        if file_sha:
            self.hashes[file_sha] = scene


def find_anchor(rows: list[dict[str, Any]], scene_idx0: int) -> int:
    """Row index of the LAST user message containing this scene's prompt."""
    hit = -1
    for r in rows:
        if r["role"] == "user" and scene_idx0 in r["hits"]:
            hit = r["i"]
    return hit


def reply_failed(rows: list[dict[str, Any]], anchor: int) -> bool:
    """True if Muse's reply to this prompt (rows up to the next user message)
    contains a media-failure marker such as 'Image not found'."""
    for r in rows:
        if r["i"] <= anchor:
            continue
        if r["role"] == "user":
            break
        if r.get("failed"):
            return True
    return False


def candidate_rows(rows: list[dict[str, Any]], anchor: int, used: Used) -> list[dict[str, Any]]:
    return [
        r
        for r in rows
        if r["i"] > anchor and r["role"] == "assistant" and r["media"] and r["id"] not in used.ids
    ]


def media_src(info: dict[str, Any], kind: str) -> str:
    if kind == "image":
        return (info.get("image") or {}).get("src", "")
    return info.get("src") or ""


def peek_assignment(
    session: MuseSession, rows: list[dict[str, Any]], anchor: int, used: Used, kind: str = "video"
) -> tuple[dict[str, Any], dict[str, Any]] | None:
    """First unused, fully mounted media row of the wanted kind after the
    anchor (no download). Returns None if the next media row is not ready yet."""
    for r in candidate_rows(rows, anchor, used):
        info = session.mount(r, kind)
        if info.get("missing"):
            return None  # DOM re-rendered; caller rescans
        label = info.get("label") or ""
        if label and label in used.labels:
            used.ids.add(r["id"])
            continue
        if kind == "video":
            if info.get("src") and info.get("duration"):
                return r, info
            if info.get("hasImage") and not info.get("isVideo"):
                continue  # an image reply, not a video
        else:
            if info.get("isVideo"):
                continue  # a video reply, not an image
            if info.get("image"):
                return r, info
        return None  # first pending media row: wait for it, do not skip ahead
    return None


def try_collect(
    session: MuseSession,
    rows: list[dict[str, Any]],
    anchor: int,
    out_base: Path,
    used: Used,
    expected_duration: int,
    kind: str = "video",
) -> dict[str, Any] | None:
    """Download the first not-yet-used reply of the wanted kind after the anchor.
    out_base has no extension; .mp4 for video, detected type for images."""
    min_bytes = MIN_CLIP_BYTES if kind == "video" else MIN_IMAGE_BYTES
    while True:
        picked = peek_assignment(session, rows, anchor, used, kind)
        if not picked:
            return None
        row, info = picked
        data = session.download(media_src(info, kind))
        if not data or len(data) < min_bytes:
            # blob may have been revoked by a re-mount; retry once with a fresh mount
            info = session.mount(row, kind)
            src = media_src(info, kind)
            data = session.download(src) if src else None
        if not data or len(data) < min_bytes:
            log(f"Could not download media from message {row['id'][:12]}; will retry.")
            return None
        file_sha = hashlib.sha256(data).hexdigest()
        if file_sha in used.hashes:
            log(f"Skipping media identical to scene {used.hashes[file_sha]:02d} ({info.get('label')})")
            used.ids.add(row["id"])
            continue
        break

    ext = ".mp4" if kind == "video" else (image_ext(data) or ".png")
    out_path = out_base.with_name(out_base.name + ext)
    if out_path.exists():
        # never silently overwrite a file the manifest does not vouch for
        backup = out_path.with_name(f"{out_base.name}.old-{int(time.time())}{ext}")
        out_path.replace(backup)
        log(f"Moved previous file to {backup.name}")
    tmp = out_path.with_name(out_path.name + ".part")
    with open(tmp, "wb") as f:
        f.write(data)
    tmp.replace(out_path)
    duration = None
    if kind == "video":
        duration = probe_duration(out_path)
        if duration is not None and abs(duration - expected_duration) > 1.5:
            log(
                f"Warning: {out_path.name} is {duration:.2f}s, expected ~{expected_duration}s. "
                "Check it is the right clip."
            )
    return {
        "message_id": row["id"],
        "label": info.get("label") or "",
        "file": out_path.name,
        "file_sha": file_sha,
        "bytes": len(data),
        "duration": duration,
        "image_size": [info["image"]["w"], info["image"]["h"]] if kind == "image" and info.get("image") else None,
    }


@dataclass
class Scene:
    prompt: str
    refs: list[Path] = field(default_factory=list)
    name: str = ""


def scene_message(scene: Scene, duration: int, kind: str) -> str:
    return build_message(scene.prompt, duration, kind)


def scene_sha(scene: Scene, duration: int, kind: str) -> str:
    """Identity of a scene: exact message text + reference file contents.
    Plain video scenes keep the v2 hash (message only) so old manifests stay valid."""
    message = scene_message(scene, duration, kind)
    if kind == "video" and not scene.refs:
        return sha256_text(message)
    parts = [kind, message] + [sha256_file(r) for r in scene.refs]
    return sha256_text("\n".join(parts))


def process_scene(
    session: MuseSession,
    idx: int,
    total: int,
    scene: Scene,
    needles: list[str],
    out_base: Path,
    manifest: dict[str, Any],
    work_dir: Path,
    used: Used,
    duration: int,
    timeout_sec: int,
    force_resend: bool,
    kind: str,
) -> tuple[bool, str]:
    key = f"{idx:02d}"
    message = scene_message(scene, duration, kind)
    prompt_sha = scene_sha(scene, duration, kind)
    entry = manifest["scenes"].get(key) or {}
    if entry.get("prompt_sha") != prompt_sha:
        if entry:
            log(f"Scene {key}: prompt or reference images changed since last run; previous state discarded.")
        entry = {"prompt_sha": prompt_sha, "status": "pending"}
    entry["prompt_preview"] = message[:80]
    if scene.refs:
        entry["refs"] = [str(r) for r in scene.refs]
    manifest["scenes"][key] = entry

    anchor = find_anchor(session.rows(needles), idx - 1)

    if force_resend or anchor < 0:
        if entry.get("status") == "sent" and not force_resend:
            return False, (
                f"Scene {key} was already sent at {entry.get('sent_at')} but its message "
                "cannot be found in the Muse thread. Not re-sending to avoid a duplicate "
                f"generation. Check muse.ai manually, then rerun with --force-resend {idx} if needed."
            )
        refs_txt = f" with {len(scene.refs)} reference file(s)" if scene.refs else ""
        log(f"Scene {key}: sending prompt ({len(message)} chars){refs_txt}...")
        try:
            session.send(message, scene.refs)
        except Exception as e:
            return False, f"Scene {key}: not sent ({e})"
        entry.update({"status": "sent", "sent_at": now_iso()})
        save_manifest(work_dir, manifest)

        # confirm the message landed in the thread (anchor must move/appear)
        confirm_deadline = time.time() + 90
        new_anchor = -1
        while time.time() < confirm_deadline:
            _wait(session.page, 2000)
            a = find_anchor(session.rows(needles), idx - 1)
            if a > anchor:
                new_anchor = a
                break
        if new_anchor < 0:
            return False, (
                f"Scene {key}: prompt was submitted but did not appear in the thread within 90s. "
                "Not retrying automatically. Check muse.ai, then rerun (the script will pick it up "
                f"if it was sent) or use --force-resend {idx}."
            )
        anchor = new_anchor
        if scene.refs:
            n_img = session.page.evaluate(session.USER_ROW_IMGS_JS, anchor)
            entry["sent_ref_images_seen"] = n_img
            save_manifest(work_dir, manifest)
            log(f"Scene {key}: sent message shows {n_img} attached image(s) (expected {len(scene.refs)}).")
    else:
        log(f"Scene {key}: prompt already in thread; waiting for / recovering its {kind} (no re-send).")

    start = time.time()
    deadline = start + timeout_sec
    while True:
        rows = session.rows(needles)
        anchor = find_anchor(rows, idx - 1)
        if anchor < 0:
            return False, f"Scene {key}: lost track of the prompt message in the thread."
        got = try_collect(session, rows, anchor, out_base, used, duration, kind)
        if got:
            entry.update({"status": "done", "done_at": now_iso(), **got})
            save_manifest(work_dir, manifest)
            used.add(idx, got["message_id"], got["label"], got["file_sha"])
            extra = f"{got['duration']:.2f}s" if got.get("duration") else ""
            if got.get("image_size"):
                extra = f"{got['image_size'][0]}x{got['image_size'][1]}"
            log(
                f"Scene {key}/{total:02d} saved: {got['file']} <- {got['label'] or got['message_id']} "
                f"({got['bytes']} bytes{', ' + extra if extra else ''})"
            )
            return True, ""
        if reply_failed(rows, anchor) and time.time() - start > 20:
            entry.update({"status": "failed", "failed_at": now_iso()})
            save_manifest(work_dir, manifest)
            return False, (
                f"Scene {key}: Muse replied but the {kind} is missing ('not found / unavailable'). "
                "This is a Muse-side generation failure; it already cost one generation. "
                f"Regenerating needs --force-resend {idx} (one more generation) - ask the user first."
            )
        if time.time() >= deadline:
            break
        log(f"Scene {key}: waiting for Muse to finish... ({int(time.time() - start)}s)")
        _wait(session.page, 5000)

    save_manifest(work_dir, manifest)
    return False, (
        f"Scene {key}: no {kind} after {timeout_sec}s. The prompt stays marked as sent; "
        "rerun the same command later and it will collect the result without re-sending."
    )


# --------------------------------------------------------------------------
# pipeline
# --------------------------------------------------------------------------


def _as_scenes(prompts: list[Any]) -> list[Scene]:
    return [p if isinstance(p, Scene) else Scene(prompt=p) for p in prompts]


def run_pipeline(
    prompts: list[Any],
    output_video: str | None = None,
    work_dir: str | None = None,
    timeout_per_clip: int = 900,
    headless: bool = True,
    duration: int = 10,
    dry_run: bool = False,
    force_resend: set[int] | None = None,
    no_stitch: bool = False,
    kind: str = "video",
) -> dict[str, Any]:
    """prompts: list of str or Scene. kind: "video" (default) or "image"."""
    scenes = _as_scenes(prompts)
    force_resend = force_resend or set()
    if kind == "image":
        no_stitch = True
    final_path = Path(output_video).resolve() if output_video else None
    if work_dir:
        temp_dir = Path(work_dir).resolve()
    elif final_path:
        temp_dir = final_path.parent / "temp_clips"
    else:
        raise ValueError("work_dir is required when there is no output path")
    temp_dir.mkdir(parents=True, exist_ok=True)

    for s in scenes:
        for r in s.refs:
            if not r.exists():
                raise ValueError(f"Reference file not found: {r}")

    log(f"Muse {'image' if kind == 'image' else 'video'} run: {len(scenes)} scene(s), work dir {temp_dir}"
        + (" (DRY RUN: nothing will be sent)" if dry_run else ""))

    messages = [scene_message(s, duration, kind) for s in scenes]
    needles = build_needles(messages)
    manifest = load_manifest(temp_dir)
    out_bases = [temp_dir / (s.name or f"scene_{i:02d}") for i, s in enumerate(scenes, start=1)]
    if len({b.name for b in out_bases}) != len(out_bases):
        raise ValueError("Scene names must be unique.")

    def done_path(i: int) -> Path | None:
        entry = manifest["scenes"].get(f"{i:02d}") or {}
        if entry.get("status") != "done":
            return None
        p = temp_dir / (entry.get("file") or out_bases[i - 1].name + ".mp4")
        if p.stem != out_bases[i - 1].name:
            return None
        if entry.get("prompt_sha") != scene_sha(scenes[i - 1], duration, kind):
            return None
        if not p.exists() or entry.get("file_sha") != sha256_file(p):
            return None
        return p

    used = Used()
    todo: list[int] = []
    for i in range(1, len(scenes) + 1):
        p = None if i in force_resend else done_path(i)
        if p:
            entry = manifest["scenes"][f"{i:02d}"]
            used.add(i, entry.get("message_id", ""), entry.get("label", ""), entry["file_sha"])
        else:
            todo.append(i)

    if not todo:
        log("All scenes already downloaded and verified (manifest).")

    session: MuseSession | None = None
    try:
        if todo:
            session = MuseSession(headless=headless)
            if not session.open():
                return {"success": False, "error": "Muse chat input not found (login expired?)."}

        if dry_run:
            report = []
            rows = session.rows(needles) if session else []
            for i in range(1, len(scenes) + 1):
                if i not in todo:
                    report.append({"scene": i, "action": "skip (done)"})
                    continue
                anchor = find_anchor(rows, i - 1)
                entry = manifest["scenes"].get(f"{i:02d}") or {}
                refs_txt = f", attaches {len(scenes[i - 1].refs)} ref(s)" if scenes[i - 1].refs else ""
                if i in force_resend:
                    action = f"SEND (forced{refs_txt})"
                elif anchor >= 0:
                    picked = peek_assignment(session, rows, anchor, used, kind)
                    if picked:
                        row, info = picked
                        used.add(i, row["id"], info.get("label", ""))
                        dur = info.get("duration")
                        dur_txt = f" ({dur:.1f}s)" if dur and kind == "video" else ""
                        action = (
                            f"recover from thread (no send) <- {info.get('label') or row['id']}{dur_txt}"
                        )
                    elif reply_failed(rows, anchor):
                        action = f"FAILED on Muse side ({kind} not found); needs --force-resend {i}"
                    else:
                        action = f"recover from thread (no send); {kind} not ready yet, will wait"
                elif entry.get("status") == "sent":
                    action = "BLOCKED: marked sent but not found in thread (needs --force-resend)"
                else:
                    action = f"SEND (new prompt, costs one generation{refs_txt})"
                report.append({"scene": i, "action": action})
            for r in report:
                log(f"Scene {r['scene']:02d}: {r['action']}")
            sends = sum(1 for r in report if r["action"].startswith("SEND"))
            return {"success": True, "dry_run": True, "generations_to_send": sends, "plan": report}

        for i in todo:
            log(f">>> [Scene {i}/{len(scenes)}]")
            ok, err = process_scene(
                session=session,
                idx=i,
                total=len(scenes),
                scene=scenes[i - 1],
                needles=needles,
                out_base=out_bases[i - 1],
                manifest=manifest,
                work_dir=temp_dir,
                used=used,
                duration=duration,
                timeout_sec=timeout_per_clip,
                force_resend=i in force_resend,
                kind=kind,
            )
            if not ok:
                log(err)
                return {
                    "success": False,
                    "error": err,
                    "completed": [str(p) for k in range(1, len(scenes) + 1) if (p := done_path(k))],
                    "manifest": str(temp_dir / MANIFEST_NAME),
                }
    finally:
        if session:
            session.close()

    outputs = [done_path(i) for i in range(1, len(scenes) + 1)]
    if any(p is None for p in outputs):
        return {"success": False, "error": "Some scenes are not verified after the run."}
    clips = [str(p) for p in outputs]

    if no_stitch or not final_path:
        return {"success": True, "clips": clips}

    return {"success": True, "clips": clips}


def parse_prompts(data: Any, base_dir: Path | None = None) -> list[Scene]:
    """Accepts a list (or {"scenes": [...]}) of either strings or objects
    {"prompt": str, "refs": [paths], "name": str}. Relative ref paths are
    resolved against base_dir (the prompts file's folder)."""
    if isinstance(data, list):
        items = data
    elif isinstance(data, dict) and "scenes" in data:
        items = data["scenes"]
    else:
        raise ValueError("JSON must be a list of prompts or an object with a 'scenes' list.")
    base_dir = base_dir or Path.cwd()
    scenes = []
    for it in items:
        if isinstance(it, str):
            if it.strip():
                scenes.append(Scene(prompt=it))
            continue
        it = it or {}
        prompt = it.get("prompt", "")
        if not prompt.strip():
            continue
        refs = []
        for r in it.get("refs", []) or []:
            p = Path(r)
            refs.append((p if p.is_absolute() else base_dir / p).resolve())
        scenes.append(Scene(prompt=prompt, refs=refs, name=it.get("name", "") or ""))
    return scenes
