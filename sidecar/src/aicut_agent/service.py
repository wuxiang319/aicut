"""Local HTTP service used by Shotcut's AI menu.

Shotcut starts this process with AICUT_SERVICE_PORT / AICUT_SERVICE_TOKEN /
AICUT_PARENT_PID. It listens on 127.0.0.1 only, requires the bearer token,
rejects browser requests (Origin header) and exits when Shotcut exits.

    GET  /health
    GET  /config/schema          settings dialog model (secrets never returned)
    PUT  /config                 {section: {key: value}}
    GET  /voices?engine=azure|edge|openai[&refresh=1]   voice dropdown items
    GET  /effects                effect presets and transition types (effects.catalog())
    GET  /stock/search?q=&kind=video|image|music|sfx[&provider&orientation&min_sec&max_sec&page&count]
    POST /stock/download         {id, quality?=hd, to_timeline?, at?=end|playhead} -> {path, credit, cached, file, clip?}
    POST /stock/preview          {id, hd?} -> {path, credit}   (在线素材 panel)
    GET  /templates?kind=        模板 list; POST /templates/apply|save_from_clip|delete
    GET  /publish/status[?check=1]   一键发布 login state per platform (check=1 verifies in a hidden browser)
    POST /publish/logout {platform}; POST /publish/suggest {file?} -> {title, description, tags}
         (publishing and QR login are tasks: "publish", "publish_login")
    GET  /record/devices         录音 / 录屏: microphones, loopback devices, monitors
    POST /record/start {mode: audio|screen, mic, system, monitor, fps, title}; GET /record/status;
         POST /record/pause|resume|stop   (the recording runs in its own process, see recorder.py)
         (transcription + summary is the task "meeting_notes")
    POST /tasks                  {name, params} -> {id}
    GET  /tasks/{id}             {state, progress, message, result, error}
    POST /tasks/{id}/cancel
    POST /chat/sessions                      AI 助手 panel (see agent.py)
    POST /chat/{sid}/messages {text}
    GET  /chat/{sid}/events?after=N
    POST /chat/{sid}/confirm {id, approve}
    POST /chat/{sid}/cancel
"""

from __future__ import annotations

import asyncio
import ctypes
import hmac
import logging
import os
import secrets
import sys

import uvicorn
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route

from . import __version__, logs
from .agent import ChatManager
from .ai.voices import list_voices
from .config import Config
from .pipelines import PIPELINES, runner
from .tasks import TaskManager

log = logging.getLogger("aicut.service")


def create_app(token: str, cfg: Config, tasks: TaskManager) -> Starlette:
    def error(message: str, status: int) -> JSONResponse:
        return JSONResponse({"error": message}, status_code=status)

    async def health(_: Request):
        return JSONResponse({"ok": True, "version": __version__, "tasks": list(PIPELINES)})

    async def schema(_: Request):
        cfg.reload()
        return JSONResponse(cfg.schema())

    async def put_config(request: Request):
        try:
            cfg.update(await request.json())
        except (KeyError, ValueError, TypeError) as e:
            return error(str(e), 400)
        return JSONResponse(cfg.schema())

    async def voices(request: Request):
        engine = request.query_params.get("engine", "azure")
        try:
            cfg.reload()
            items = await list_voices(cfg, engine, request.query_params.get("refresh") == "1")
        except Exception as e:  # missing key, network...
            return error(f"无法获取 {engine} 音色列表：{e}", 502)
        return JSONResponse({"engine": engine, "voices": items})

    async def effect_catalog(_: Request):
        from . import effects

        return JSONResponse(effects.catalog())

    async def stock_search(request: Request):
        from . import stock

        q = request.query_params

        def num(name):
            v = q.get(name)
            return float(v) if v not in (None, "") else None

        try:
            cfg.reload()
            res = await stock.search(cfg, q.get("q", ""), q.get("kind", "video"), provider=q.get("provider") or None,
                                     orientation=q.get("orientation") or None, min_sec=num("min_sec"),
                                     max_sec=num("max_sec"), page=int(q.get("page") or 1),
                                     count=int(q.get("count") or 12), commercial_ok=q.get("commercial_ok") == "1")
        except (stock.StockError, ValueError) as e:
            return error(str(e), 400)
        thumbs = await stock.thumbnails(cfg, res["items"])
        for it in res["items"]:
            it["thumb_path"] = thumbs.get(it["id"], "")
            it["label"] = stock.label_for(it)
            it["downloaded"] = stock.downloaded_path(cfg, it) or ""
        return JSONResponse(res)

    async def stock_download(request: Request):
        from . import stock
        from .client import ShotcutClient, ShotcutError

        body = await request.json()
        try:
            got = await stock.download(cfg, body.get("id", ""), body.get("quality") or "hd")
        except stock.StockError as e:
            return error(str(e), 400)
        out = {k: got[k] for k in ("path", "credit", "cached", "file")}
        if body.get("to_timeline"):
            try:
                async with ShotcutClient() as sc:
                    out["clip"] = await stock.place(lambda m, p: sc.call(m, p), got["path"], got["item"]["kind"],
                                                    body.get("at") or "end")
            except ShotcutError as e:
                return JSONResponse({**out, "error": f"已下载，但没能放上时间线：{e.message}"}, status_code=409)
        return JSONResponse(out)

    async def stock_preview(request: Request):
        """{id, hd?} -> {path}: a low-res preview, or the HD file when hd (used when the timeline is
        empty, because the first opened file sets the video mode)."""
        from . import stock

        body = await request.json()
        try:
            item = await stock.get_item(cfg, body.get("id", ""))
            if body.get("hd") and item["kind"] in ("video", "image"):
                path = (await stock.download(cfg, item["id"], "hd", item=item))["path"]
            else:
                path = str(await stock.preview_file(cfg, item))
        except stock.StockError as e:
            return error(str(e), 400)
        return JSONResponse({"path": path, "credit": stock.credit(item)})

    async def record_devices(_: Request):
        from . import recorder

        try:
            cfg.reload()
            data = await asyncio.to_thread(recorder.list_audio_devices)
            data["monitors"] = await asyncio.to_thread(recorder.list_monitors)
        except recorder.RecorderError as e:
            return error(str(e), 409)
        data["output_dir"] = str(recorder.recordings_root(cfg))
        data["fps"] = int(cfg.get("recorder", "fps") or 15)
        return JSONResponse(data)

    async def record_start(request: Request):
        from . import recorder

        body = await request.json()
        try:
            cfg.reload()
            st = await asyncio.to_thread(lambda: recorder.start(cfg, **{k: v for k, v in body.items() if v is not None}))
        except (recorder.RecorderError, TypeError) as e:
            return error(str(e), 409)
        return JSONResponse(st)

    async def record_status(_: Request):
        from . import recorder

        return JSONResponse(await asyncio.to_thread(recorder.status))

    async def record_command(request: Request):
        from . import recorder

        try:
            return JSONResponse(await asyncio.to_thread(recorder.command, request.path_params["cmd"]))
        except recorder.RecorderError as e:
            return error(str(e), 409)

    async def template_list(request: Request):
        from . import templates

        return JSONResponse({"templates": templates.list_templates(request.query_params.get("kind") or None),
                             "dir": str(templates.templates_dir())})

    async def template_action(request: Request):
        """POST /templates/{action}: apply {name, uuids?, track?, title?, subtitle_track?} |
        save_from_clip {name, uuid | track, description?} | delete {name}."""
        from . import templates
        from .client import ShotcutClient, ShotcutError

        action = request.path_params["action"]
        body = await request.json()
        try:
            if action == "delete":
                templates.delete(body.get("name", ""))
                return JSONResponse({"deleted": body.get("name")})
            async with ShotcutClient() as sc:
                call = lambda m, p: sc.call(m, p)  # noqa: E731
                if action == "apply":
                    r = await templates.apply(call, body.get("name", ""), uuids=body.get("uuids"), track=body.get("track"),
                                              title=body.get("title") or "", subtitle_track=body.get("subtitle_track"))
                elif action == "save_from_clip":
                    t = await templates.save_from_clip(call, body.get("name", ""), uuid=body.get("uuid"),
                                                       track=body.get("track"), description=body.get("description") or "")
                    r = {"saved": t["name"], "description": t["description"]}
                else:
                    return error(f"unknown action '{action}'", 404)
        except templates.TemplateError as e:
            return error(str(e), 400)
        except ShotcutError as e:
            return error(e.message, 409)
        return JSONResponse(r)

    async def start_task(request: Request):
        body = await request.json()
        try:
            task = tasks.start(body.get("name", ""), runner(cfg, body.get("name", ""), body.get("params") or {}))
        except KeyError as e:
            return error(str(e), 400)
        return JSONResponse({"id": task.id})

    async def get_task(request: Request):
        try:
            return JSONResponse(tasks.get(request.path_params["id"]).to_dict())
        except KeyError as e:
            return error(str(e), 404)

    async def cancel_task(request: Request):
        try:
            return JSONResponse(tasks.cancel(request.path_params["id"]).to_dict())
        except KeyError as e:
            return error(str(e), 404)

    async def publish_status(request: Request):
        from . import publish

        keys = list(publish.PLATFORMS)
        if request.query_params.get("check") == "1":
            items = []
            for k in keys:
                try:
                    items.append(await publish.check(k))
                except Exception as e:  # browser missing, profile locked...
                    items.append({**publish.status(k), "error": str(e)})
        else:
            items = [publish.status(k) for k in keys]
        return JSONResponse({"platforms": items, "dir": str(publish.publish_root())})

    async def publish_logout(request: Request):
        from . import publish

        try:
            key = publish.resolve(str((await request.json()).get("platform") or "")).key
            return JSONResponse(publish.logout(key))
        except publish.PublishError as e:
            return error(str(e), 409)

    async def publish_suggest(request: Request):
        """{file?} -> {title, description, tags} written by the LLM from the project's subtitles and a frame."""
        from . import publish
        from .client import ShotcutClient

        body = await request.json()
        text = str(body.get("text") or "")
        if "text" not in body:  # the AICut dialog sends it: it is modal and would hold remote calls
            try:
                async with asyncio.timeout(5):
                    async with ShotcutClient() as sc:
                        text = await publish.project_text(sc)
            except Exception:
                pass
        try:
            cfg.reload()
            return JSONResponse(await publish.suggest(cfg, str(body.get("file") or ""), text))
        except Exception as e:
            return error(f"AI 写标题失败：{e}", 502)

    chats = ChatManager(cfg)

    async def chat_new(request: Request):
        try:
            body = await request.json()
        except ValueError:
            body = {}
        if (body or {}).get("resume"):
            try:
                s = chats.resume(str(body["resume"]))
            except KeyError as e:
                return error(str(e), 404)
            return JSONResponse({"session": s.id, "project": s.project, "title": s.title})
        return JSONResponse({"session": chats.new().id})

    async def chat_history(_: Request):
        return JSONResponse({"chats": chats.history()})

    async def chat_history_delete(request: Request):
        return JSONResponse({"deleted": chats.delete(str((await request.json()).get("id") or ""))})

    def with_session(fn):
        async def handler(request: Request):
            try:
                session = chats.get(request.path_params["sid"])
            except KeyError as e:
                return error(str(e), 404)
            try:
                return await fn(request, session)
            except RuntimeError as e:
                return error(str(e), 409)
        return handler

    async def chat_message(request: Request, session):
        text = ((await request.json()).get("text") or "").strip()
        if not text:
            return error("empty message", 400)
        session.start(text)
        return JSONResponse({"ok": True})

    async def chat_events(request: Request, session):
        after = int(request.query_params.get("after") or 0)
        return JSONResponse({"events": session.events_after(after), "running": session.running})

    async def chat_confirm(request: Request, session):
        body = await request.json()
        session.answer(body.get("id", ""), bool(body.get("approve")))
        return JSONResponse({"ok": True})

    async def chat_cancel(_: Request, session):
        session.cancel()
        return JSONResponse({"ok": True})

    def guarded(handler):
        async def endpoint(request: Request):
            if request.headers.get("origin"):
                return error("browser requests are not allowed", 403)
            auth = request.headers.get("authorization", "")
            if not hmac.compare_digest(auth.encode(), f"Bearer {token}".encode()):
                return error("invalid token", 401)
            return await handler(request)
        return endpoint

    return Starlette(routes=[
        Route("/health", guarded(health)),
        Route("/config/schema", guarded(schema)),
        Route("/config", guarded(put_config), methods=["PUT"]),
        Route("/voices", guarded(voices)),
        Route("/effects", guarded(effect_catalog)),
        Route("/stock/search", guarded(stock_search)),
        Route("/stock/download", guarded(stock_download), methods=["POST"]),
        Route("/stock/preview", guarded(stock_preview), methods=["POST"]),
        Route("/templates", guarded(template_list)),
        Route("/templates/{action}", guarded(template_action), methods=["POST"]),
        Route("/record/devices", guarded(record_devices)),
        Route("/record/start", guarded(record_start), methods=["POST"]),
        Route("/record/status", guarded(record_status)),
        Route("/record/{cmd}", guarded(record_command), methods=["POST"]),
        Route("/publish/status", guarded(publish_status)),
        Route("/publish/logout", guarded(publish_logout), methods=["POST"]),
        Route("/publish/suggest", guarded(publish_suggest), methods=["POST"]),
        Route("/tasks", guarded(start_task), methods=["POST"]),
        Route("/tasks/{id}", guarded(get_task)),
        Route("/tasks/{id}/cancel", guarded(cancel_task), methods=["POST"]),
        Route("/chat/sessions", guarded(chat_new), methods=["POST"]),
        Route("/chat/history", guarded(chat_history)),
        Route("/chat/history/delete", guarded(chat_history_delete), methods=["POST"]),
        Route("/chat/{sid}/messages", guarded(with_session(chat_message)), methods=["POST"]),
        Route("/chat/{sid}/events", guarded(with_session(chat_events))),
        Route("/chat/{sid}/confirm", guarded(with_session(chat_confirm)), methods=["POST"]),
        Route("/chat/{sid}/cancel", guarded(with_session(chat_cancel)), methods=["POST"]),
    ])


async def _watch_parent(pid: int, server: uvicorn.Server) -> None:
    """Stops the service when the Shotcut process that started it goes away."""
    SYNCHRONIZE = 0x00100000
    kernel32 = ctypes.windll.kernel32
    handle = kernel32.OpenProcess(SYNCHRONIZE, False, pid)
    if not handle:
        return
    try:
        while kernel32.WaitForSingleObject(handle, 0) != 0:  # WAIT_OBJECT_0
            await asyncio.sleep(2)
    finally:
        kernel32.CloseHandle(handle)
    log.info("Shotcut (pid %s) exited; stopping AI service", pid)
    server.should_exit = True


async def _serve(port: int, token: str) -> None:
    cfg = Config()
    tasks = TaskManager()
    app = create_app(token, cfg, tasks)
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning",
                                           access_log=False, log_config=None))
    watcher = None
    parent = int(os.environ.get("AICUT_PARENT_PID") or 0)
    if parent and sys.platform == "win32":
        watcher = asyncio.create_task(_watch_parent(parent, server))
    print(f"AICut AI service on http://127.0.0.1:{port} config {cfg.path}", flush=True)
    await server.serve()
    if watcher:
        watcher.cancel()
    await tasks.cancel_all()  # closes publish browser windows instead of leaving them orphaned


def main() -> None:
    log_file = logs.setup("aicut-service")
    logging.getLogger("aicut.service").info("starting v%s (python %s, log file %s)", __version__,
                                            sys.version.split()[0], log_file)
    port = int(os.environ.get("AICUT_SERVICE_PORT") or 47831)
    token = os.environ.get("AICUT_SERVICE_TOKEN") or ""
    if not token:
        token = secrets.token_hex(24)
        print(f"AICUT_SERVICE_TOKEN not set; generated token {token}", flush=True)
    asyncio.run(_serve(port, token))


if __name__ == "__main__":
    main()
