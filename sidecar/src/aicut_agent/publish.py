"""一键发布: upload a finished video to 抖音, 微信视频号, B站 (bilibili) and 小红书 by driving the creator websites in a real
Google Chrome window (through Playwright; AICUT_CHROME can point at chrome.exe).

Login: every platform has its own browser profile in %LOCALAPPDATA%\\aicut\\publish\\<platform>\\profile
(override the root with AICUT_PUBLISH_DIR). The first time, the platform's own login page with its QR
code opens in the window and the user scans it with the phone app; the profile keeps the cookies
(encrypted by the browser for this Windows account), so later runs skip the scan until the platform
expires the session. "退出登录" deletes the profile.

Publishing fills the platform's upload form (file, title, description, #topics, the 自主声明
type, 内容为个人观点或见解 by default) and clicks 发布 / 发表. When a step fails (the sites change their pages), the window stays open
so the user can finish by hand; the task waits for the success page or for the window to close.
"""

from __future__ import annotations

import asyncio
import json
import os
import re
import shutil
import time
from contextlib import asynccontextmanager, suppress
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

from .config import Config, work_dir

Progress = Callable[[str], None]


@dataclass(frozen=True)
class Platform:
    key: str
    label: str
    app: str  # what the user scans with
    start_url: str  # page that needs a login
    success: str  # URL fragment of the page shown after publishing


PLATFORMS: dict[str, Platform] = {
    "douyin": Platform("douyin", "抖音", "抖音 App", "https://creator.douyin.com/creator-micro/content/upload",
                       "creator-micro/content/manage"),
    "channels": Platform("channels", "微信视频号", "微信", "https://channels.weixin.qq.com/platform",
                         "/platform/post/list"),
    "bilibili": Platform("bilibili", "B站", "哔哩哔哩 App",
                         "https://member.bilibili.com/platform/upload/video/frame?page_from=creative_home_top_upload",
                         "/platform/upload/video/frame?success"),
    "xiaohongshu": Platform("xiaohongshu", "小红书", "小红书 App",
                            "https://creator.xiaohongshu.com/publish/publish?source=official",
                            "publish/success"),
}
ALIASES = {"抖音": "douyin", "douyin": "douyin", "视频号": "channels", "微信视频号": "channels", "wechat": "channels",
           "weixin": "channels", "channels": "channels", "tencent": "channels",
           "b站": "bilibili", "哔哩哔哩": "bilibili", "bilibili": "bilibili", "bili": "bilibili", "bstation": "bilibili",
           "小红书": "xiaohongshu", "xiaohongshu": "xiaohongshu", "xhs": "xiaohongshu", "rednote": "xiaohongshu",
           "红书": "xiaohongshu"}
VIDEO_EXTS = {".mp4", ".mov", ".m4v", ".webm", ".mkv", ".avi"}
LOGIN_TIMEOUT = 300  # seconds to scan the QR code
MANUAL_TIMEOUT = 1800  # seconds the user has to finish by hand
UPLOAD_TIMEOUT = 3600
DEFAULT_DECLARATION = "内容为个人观点或见解"
DECLARATIONS = ["内容为个人观点或见解", "内容由AI生成", "内容为转载信息", ""]


class PublishError(RuntimeError):
    pass


def resolve(name: str) -> Platform:
    key = ALIASES.get((name or "").strip().lower(), ALIASES.get((name or "").strip(), ""))
    if key not in PLATFORMS:
        raise PublishError(f"不支持的平台“{name}”（支持：抖音 douyin、微信视频号 channels、B站 bilibili、小红书 xiaohongshu）")
    return PLATFORMS[key]


def publish_root() -> Path:
    env = os.environ.get("AICUT_PUBLISH_DIR")
    if env:
        return Path(env)
    return Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData" / "Local") / "aicut" / "publish"


def profile_dir(key: str) -> Path:
    return publish_root() / key / "profile"


def _state_path(key: str) -> Path:
    return publish_root() / key / "state.json"


def read_state(key: str) -> dict[str, Any]:
    try:
        return json.loads(_state_path(key).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def write_state(key: str, **values: Any) -> dict[str, Any]:
    state = {**read_state(key), **values}
    p = _state_path(key)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(state, ensure_ascii=False, indent=1), encoding="utf-8")
    return state


def parse_tags(tags: Any) -> list[str]:
    """'人生感悟 治愈，#海边' / ['#a', 'b'] -> ['人生感悟', '治愈', '海边'] (deduplicated, max 10)."""
    items = tags if isinstance(tags, (list, tuple)) else re.split(r"[\s,，、;；#＃]+", str(tags or ""))
    out: list[str] = []
    for t in items:
        t = re.sub(r"[\s#＃]+", "", str(t))
        if t and t not in out:
            out.append(t[:20])
    return out[:10]


def short_title(title: str) -> str:
    """视频号 短标题: 6-16 characters, letters/digits/CJK and 《》“”:+?%° only."""
    allowed = "《》“”:+?%°"
    s = "".join(c if (c.isalnum() or c in allowed) else (" " if c in ",，" else "") for c in title).strip()
    s = re.sub(r"\s+", " ", s)[:16].strip()
    if len(s) < 6:
        s = (s + "精彩视频分享")[:max(6, len(s))] if s else "精彩视频分享"
    return s


def status(key: str) -> dict[str, Any]:
    p = PLATFORMS[key]
    st = read_state(key)
    has_profile = (profile_dir(key) / "Default").exists() or (profile_dir(key) / "Local State").exists()
    logged = bool(st.get("logged_in")) and has_profile
    return {"platform": key, "label": p.label, "logged_in": logged, "account": st.get("account") or "",
            "checked_at": st.get("checked_at") or "", "last_publish": st.get("last_publish") or "",
            "has_profile": has_profile,
            "text": (f"已登录{'（' + st['account'] + '）' if st.get('account') else ''}" if logged
                     else "未登录：发布时会弹出浏览器窗口，用" + p.app + "扫码")}


def _now() -> str:
    return time.strftime("%Y-%m-%d %H:%M")


_locks: dict[str, asyncio.Lock] = {}


def _lock(key: str) -> asyncio.Lock:
    return _locks.setdefault(key, asyncio.Lock())


def find_chrome() -> str:
    """Path of Google Chrome: AICUT_CHROME, the usual install folders, then the App Paths registry key."""
    env = os.environ.get("AICUT_CHROME")
    if env and Path(env).exists():
        return env
    for base in (os.environ.get("ProgramFiles"), os.environ.get("ProgramFiles(x86)"), os.environ.get("LOCALAPPDATA")):
        if base:
            p = Path(base) / "Google" / "Chrome" / "Application" / "chrome.exe"
            if p.exists():
                return str(p)
    try:
        import winreg

        for root in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
            with suppress(OSError):
                with winreg.OpenKey(root, r"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths\chrome.exe") as k:
                    p = winreg.QueryValue(k, None)
                    if p and Path(p).exists():
                        return p
    except ImportError:  # pragma: no cover
        pass
    return ""


@asynccontextmanager
async def open_browser(key: str, headless: bool = False):
    """A persistent Google Chrome context on the platform's profile -> (context, page)."""
    try:
        from playwright.async_api import async_playwright
    except ImportError as e:  # pragma: no cover
        raise PublishError("没有安装 playwright（sidecar 依赖），请运行 uv sync") from e
    chrome = find_chrome()
    if not chrome:
        raise PublishError("没找到 Google Chrome。请安装 Chrome，或者用环境变量 AICUT_CHROME 指定 chrome.exe 的路径")
    profile = profile_dir(key)
    profile.mkdir(parents=True, exist_ok=True)
    async with async_playwright() as pw:
        try:
            ctx = await pw.chromium.launch_persistent_context(
                str(profile), executable_path=chrome, headless=headless, no_viewport=True,
                chromium_sandbox=True,  # otherwise Playwright adds --no-sandbox and Chrome shows a warning bar
                args=["--disable-blink-features=AutomationControlled", "--window-size=1280,960",
                      "--no-first-run", "--no-default-browser-check"],
                ignore_default_args=["--enable-automation"])
        except Exception as e:
            msg = str(e).splitlines()[0][:300]
            # a Chrome already running on this profile takes the launch over and the new one exits
            if any(s in msg.lower() for s in ("processsingleton", "already", "lock", "has been closed")):
                label = PLATFORMS[key].label if key in PLATFORMS else key
                raise PublishError(f"{label}用的 Chrome 窗口已经开着，请先关掉它再试") from e
            raise PublishError(f"打不开 Chrome（{chrome}）：{msg}") from e
        try:
            page = ctx.pages[0] if ctx.pages else await ctx.new_page()
            yield ctx, page
        finally:
            with suppress(Exception):
                await ctx.close()


# --- page helpers ------------------------------------------------------------------------------

async def _visible(loc) -> bool:
    try:
        return bool(await loc.count()) and await loc.first.is_visible()
    except Exception:
        return False


async def _any_text_visible(page, texts: list[str], exact: bool = True) -> str:
    for frame in page.frames:
        for t in texts:
            if await _visible(frame.get_by_text(t, exact=exact)):
                return t
    return ""


async def _find(page, selector: str, visible: bool = True):
    """First match of a CSS selector in any frame (Playwright pierces open shadow roots)."""
    for frame in page.frames:
        try:
            loc = frame.locator(selector)
            n = await loc.count()
        except Exception:
            continue
        for i in range(min(n, 6)):
            el = loc.nth(i)
            try:
                if not visible or await el.is_visible():
                    return el
            except Exception:
                continue
    return None


async def _wait_find(page, selector: str, timeout: float, visible: bool = True, what: str = ""):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        _alive(page)
        el = await _find(page, selector, visible)
        if el is not None:
            return el
        await asyncio.sleep(1)
    raise PublishError(f"页面上没找到{what or selector}")


def _alive(page) -> None:
    if page.is_closed():
        raise PublishError("浏览器窗口被关掉了")


async def _shot(page, key: str, step: str) -> str:
    out = work_dir_safe() / f"publish-{key}-{time.strftime('%Y%m%d-%H%M%S')}.png"
    with suppress(Exception):
        await page.screenshot(path=str(out))
        return str(out)
    return ""


def work_dir_safe() -> Path:
    try:
        d = work_dir(Config())
    except Exception:
        d = publish_root()
    d.mkdir(parents=True, exist_ok=True)
    return d


# --- login -------------------------------------------------------------------------------------

async def login_state(page, key: str) -> str:
    """'in' / 'out' / 'unknown' for the page currently shown."""
    url = page.url or ""
    if key == "douyin":
        if await _any_text_visible(page, ["扫码登录", "验证码登录", "密码登录", "手机号登录"]):
            return "out"
        if "creator.douyin.com/creator-micro" not in url:
            return "unknown"
        if await _find(page, 'input[type="file"]', visible=False) is not None:
            return "in"
        if await _any_text_visible(page, ["高清发布", "发布视频", "内容管理", "数据中心"], exact=False):
            return "in"
        return "unknown"
    if key == "bilibili":
        if "passport.bilibili.com" in url:
            return "out"
        if "member.bilibili.com" not in url:
            return "unknown"
        # the creator centre may redirect to the login page a moment after loading: the session cookie decides
        names = {c.get("name") for c in await page.context.cookies("https://www.bilibili.com")}
        return "in" if "SESSDATA" in names else "out"
    if key == "xiaohongshu":
        if "/login" in url:
            return "out"
        if "creator.xiaohongshu.com" not in url:
            return "unknown"
        if await _any_text_visible(page, ["发布笔记", "上传视频", "笔记管理"], exact=False):
            return "in"
        if await _any_text_visible(page, ["扫码登录", "短信登录", "手机号登录"], exact=False):
            return "out"
        return "unknown"
    # channels
    if "login.html" in url or any("open.weixin.qq.com/connect" in (f.url or "") for f in page.frames):
        return "out"
    if "channels.weixin.qq.com/platform" not in url:
        return "unknown"
    if await _any_text_visible(page, ["发表视频", "内容管理", "首页"], exact=False):
        return "in"
    return "unknown"


async def wait_login_state(page, key: str, timeout: float = 30) -> str:
    deadline = time.monotonic() + timeout
    state = "unknown"
    while time.monotonic() < deadline:
        _alive(page)
        state = await login_state(page, key)
        if state != "unknown":
            # the 视频号 shell redirects to login.html a moment after loading: confirm "in" once more
            if state == "in" and key in ("channels", "bilibili"):
                await asyncio.sleep(2)
                state = await login_state(page, key)
            return state
        await asyncio.sleep(1)
    return state


async def _account_name(page, key: str) -> str:
    try:
        if key == "douyin":
            data = await asyncio.wait_for(page.evaluate(
                "fetch('/web/api/media/user/info/', {credentials: 'include'}).then(r => r.json())"
                ".catch(() => ({}))"), 10)
            user = (data or {}).get("user") or {}
            return str(user.get("nickname") or "")[:40]
        if key == "bilibili":
            data = await asyncio.wait_for(page.evaluate(
                "fetch('https://api.bilibili.com/x/web-interface/nav', {credentials: 'include'})"
                ".then(r => r.json()).catch(() => ({}))"), 10)
            return str(((data or {}).get("data") or {}).get("uname") or "")[:40]
        if key == "xiaohongshu":
            lines = (await page.evaluate("document.body.innerText")).splitlines()[:4]
            name = next((l.strip() for l in lines[1:] if l.strip() and l.strip() != "发布笔记"), "")
            return name[:40]
        for sel in (".finder-nickname", "[class*='finder-nickname']", ".account-name", "[class*='nickname']"):
            el = await _find(page, sel)
            if el is not None:
                txt = (await el.inner_text()).strip()
                if txt:
                    return txt.splitlines()[0][:40]
    except Exception:
        pass
    return ""


async def ensure_login(page, key: str, progress: Progress, timeout: float = LOGIN_TIMEOUT) -> str:
    """Opens the platform; if it asks for a login, waits for the QR scan. Returns the account name."""
    p = PLATFORMS[key]
    await page.goto(p.start_url, wait_until="domcontentloaded", timeout=90000)
    state = await wait_login_state(page, key, 40)
    if state == "unknown":
        shot = await _shot(page, key, "login")
        raise PublishError(f"{p.label}的创作者页面打不开或认不出来（截图：{shot}）")
    if state == "out":
        write_state(key, logged_in=False)
        with suppress(Exception):
            await page.bring_to_front()
        progress(f"请用{p.app}扫描浏览器窗口里的二维码，登录{p.label}（{max(1, round(timeout / 60))} 分钟内）…\n"
                 "如果要求短信或实名验证，也在那个窗口里完成。")
        deadline = time.monotonic() + timeout
        while True:
            await asyncio.sleep(2)
            _alive(page)
            if await login_state(page, key) == "in":
                await asyncio.sleep(2)
                if await login_state(page, key) == "in":
                    break
            if time.monotonic() > deadline:
                raise PublishError(f"等{p.label}扫码登录超时了（{max(1, round(timeout / 60))} 分钟）")
        progress(f"{p.label}登录成功")
    account = await _account_name(page, key)
    write_state(key, logged_in=True, checked_at=_now(), **({"account": account} if account else {}))
    return account or read_state(key).get("account", "")


async def login(key: str, progress: Progress, timeout: float = LOGIN_TIMEOUT) -> dict[str, Any]:
    async with _lock(key):
        async with open_browser(key) as (_ctx, page):
            account = await ensure_login(page, key, progress, timeout)
    return status(key) | {"account": account}


async def check(key: str) -> dict[str, Any]:
    """Opens the platform in a hidden window to see whether the saved login still works."""
    if not status(key)["has_profile"]:
        return status(key)
    async with _lock(key):
        async with open_browser(key, headless=True) as (_ctx, page):
            await page.goto(PLATFORMS[key].start_url, wait_until="domcontentloaded", timeout=60000)
            state = await wait_login_state(page, key, 30)
            if state == "in":
                account = await _account_name(page, key)
                write_state(key, logged_in=True, checked_at=_now(), **({"account": account} if account else {}))
            elif state == "out":
                write_state(key, logged_in=False, checked_at=_now())
    return status(key)


def logout(key: str) -> dict[str, Any]:
    if _lock(key).locked():
        raise PublishError(f"{PLATFORMS[key].label}正在发布或登录，稍后再退出")
    shutil.rmtree(profile_dir(key), ignore_errors=True)
    if profile_dir(key).exists():
        raise PublishError(f"删不掉 {profile_dir(key)}（发布浏览器窗口还开着？）")
    _state_path(key).unlink(missing_ok=True)
    return status(key)


# --- publishing --------------------------------------------------------------------------------

@dataclass
class Job:
    file: str
    title: str
    description: str
    tags: list[str]
    declaration: str = DEFAULT_DECLARATION  # 自主声明 / 视频标注; "" = none
    auto_submit: bool = True


async def _type_into(page, el, text: str) -> None:
    await el.click()
    await page.keyboard.press("Control+A")
    await page.keyboard.press("Delete")
    if text:
        await page.keyboard.insert_text(text)


async def _type_tags(page, tags: list[str]) -> None:
    for tag in tags:
        await page.keyboard.type(" #" + tag, delay=30)
        await asyncio.sleep(0.8)
        await page.keyboard.press("Space")
    await page.keyboard.press("Escape")


async def _click_text(page, texts: list[str], exact: bool = True) -> bool:
    for frame in page.frames:
        for t in texts:
            loc = frame.get_by_text(t, exact=exact)
            if await _visible(loc):
                with suppress(Exception):
                    await loc.first.click(timeout=5000)
                    return True
    return False


async def _douyin_fill(page, job: Job, progress: Progress, notes: list[str]) -> None:
    if "content/upload" not in page.url:
        await page.goto(PLATFORMS["douyin"].start_url, wait_until="domcontentloaded", timeout=90000)
    file_input = await _wait_find(page, 'input[type="file"]', 60, visible=False, what="上传视频的按钮")
    await file_input.set_input_files(job.file)
    progress("抖音：上传视频中…")
    title = await _wait_find(page, 'input[placeholder*="作品标题"]', 180, what="标题输入框")
    await title.fill(job.title[:30])
    editor = await _wait_find(page, 'div.zone-container[contenteditable="true"], div[contenteditable="true"]', 60,
                              what="简介输入框")
    await _type_into(page, editor, job.description.strip())
    await _type_tags(page, job.tags)
    await _douyin_wait_upload(page, job, progress)
    if job.declaration:
        progress(f"抖音：视频已上传，自主声明选“{job.declaration}”…")
        if not await _douyin_declare(page, job.declaration):
            notes.append(f"抖音：没能把自主声明设成“{job.declaration}”，可以发布前在窗口里手动选")


async def douyin_upload_state(page) -> tuple[str, str]:
    """('failed' | 'done' | 'uploading' | 'unknown', status text) from the preview panel."""
    texts = []
    for frame in page.frames:
        with suppress(Exception):
            texts.append(await frame.evaluate("document.body ? document.body.innerText : ''"))
    # drop the fixed hint under the 发布 button ("…如作品还在上传中，请勿关闭页面，等待上传发布完成。")
    body = re.sub(r"[^\n。]*上传中，请勿关闭页面[^\n。]*。?", "", "\n".join(texts))
    if "上传失败" in body:
        return "failed", "上传失败"
    pct = re.search(r"(\d{1,3})%", body)
    left = re.search(r"剩余时间[:：]\s*([^\n]+)", body)
    speed = re.search(r"当前速度[:：]\s*([^\n]+)", body)
    text = "，".join(x for x in (pct and pct.group(0), left and "剩余 " + left.group(1).strip(),
                                speed and speed.group(1).strip()) if x)
    if "取消上传" in body or "上传中" in body or (pct and pct.group(1) != "100"):
        return "uploading", text
    if "重新上传" in body:  # shown next to the preview once the upload went through
        return "done", ""
    return "unknown", text


async def _douyin_wait_upload(page, job: Job, progress: Progress, retries: int = 2) -> None:
    started = time.monotonic()
    failures = 0
    while True:
        _alive(page)
        state, text = await douyin_upload_state(page)
        if state == "done":
            return
        if state == "failed":
            failures += 1
            if failures > retries:
                raise PublishError(f"抖音上传失败（重试了 {retries} 次；网络或代理可能拦了上传）")
            progress(f"抖音：上传失败，重新上传（第 {failures} 次）…")
            if not await _click_text(page, ["重新上传"], exact=False):
                raise PublishError("抖音上传失败，也没找到“重新上传”")
            await asyncio.sleep(1.5)
            fi = await _find(page, 'input[type="file"]', visible=False)
            if fi is not None:
                with suppress(Exception):
                    await fi.set_input_files(job.file)
            await asyncio.sleep(3)
            continue
        waited = time.monotonic() - started
        if waited > UPLOAD_TIMEOUT:
            raise PublishError("抖音上传超时")
        progress(f"抖音：上传视频中… {text}（{int(waited)} 秒）")
        await asyncio.sleep(2)


async def _douyin_declare(page, declaration: str) -> bool:
    """自主声明: open the picker, choose the type (single choice), confirm."""
    with suppress(Exception):
        await page.keyboard.press("Escape")
        await page.evaluate("() => document.activeElement && document.activeElement.blur && document.activeElement.blur()")
    opened = await _click_text(page, ["请选择自主声明", "添加自主声明", "请选择声明类型"], exact=False)
    if not opened:  # already set: click the value next to the 自主声明 label
        label = page.get_by_text("自主声明", exact=True)
        if await _visible(label):
            row = label.first.locator("xpath=following-sibling::*[1]")
            with suppress(Exception):
                await row.click(timeout=5000)
                opened = True
    if not opened:
        return False
    await asyncio.sleep(1.2)
    dialog = page.locator(".semi-modal-content, .semi-modal, [role='dialog']").filter(has_text=declaration)
    if not await _visible(dialog):
        await page.keyboard.press("Escape")
        return False
    option = dialog.first.locator("label").filter(has_text=declaration)
    target = option.first if await option.count() else dialog.first.get_by_text(declaration, exact=True).first
    try:
        await target.click(timeout=5000)
    except Exception:
        await target.click(timeout=5000, force=True)
    await asyncio.sleep(0.4)
    for name in ("确定", "确认"):
        btn = dialog.first.get_by_role("button", name=name)
        if await _visible(btn):
            await btn.first.click(timeout=5000)
            break
    await asyncio.sleep(0.8)
    return await _any_text_visible(page, [declaration]) != ""


async def _douyin_cover_prompt(page) -> None:
    if await _any_text_visible(page, ["请设置封面后再发布"], exact=False):
        cover = await _find(page, '[class^="recommendCover-"], [class*="recommendCover"]')
        if cover is not None:
            with suppress(Exception):
                await cover.click(timeout=3000)
                await asyncio.sleep(1)
                await _click_text(page, ["确定"])


async def _douyin_submit(page, progress: Progress) -> None:
    deadline = time.monotonic() + 600
    told = False
    while time.monotonic() < deadline:
        _alive(page)
        if PLATFORMS["douyin"].success in page.url:
            return
        if await _any_text_visible(page, ["获取验证码", "身份验证", "短信验证"], exact=False):
            if not told:
                progress("抖音要求验证身份：请在浏览器窗口里完成验证，之后会自动发布…")
                told = True
        await _douyin_cover_prompt(page)
        btn = page.get_by_role("button", name="发布", exact=True)
        if await _visible(btn):
            with suppress(Exception):
                await btn.first.click(timeout=3000)
        for _ in range(6):
            await asyncio.sleep(0.5)
            if PLATFORMS["douyin"].success in page.url:
                return
    raise PublishError("点了“发布”但没有进入作品管理页")


async def _channels_fill(page, job: Job, progress: Progress, notes: list[str]) -> None:
    entry = page.locator("button.weui-desktop-btn, button").filter(has_text="发表视频")
    for _ in range(30):
        if await _visible(entry) or "/post/create" in page.url:
            break
        await asyncio.sleep(1)
    if "/post/create" not in page.url:
        if await _visible(entry):
            await entry.first.click()
        else:
            await page.goto("https://channels.weixin.qq.com/platform/post/create", wait_until="domcontentloaded")
    with suppress(Exception):
        await page.wait_for_url("**/platform/post/create**", timeout=60000)
    file_input = await _wait_find(page, 'input[type="file"]', 90, visible=False, what="上传视频的按钮")
    await file_input.set_input_files(job.file)
    progress("微信视频号：上传视频中…")
    editor = await _wait_find(page, "div.input-editor", 120, what="视频描述输入框")
    for _ in range(4):  # a "切换视频号" dialog sometimes covers the form
        try:
            await editor.click(timeout=5000)
            break
        except Exception:
            await _click_text(page, ["取消"])
            await page.keyboard.press("Escape")
    await page.keyboard.press("Control+A")
    await page.keyboard.press("Delete")
    body = job.title.strip()
    if job.description.strip() and job.description.strip() != body:
        body += "\n" + job.description.strip()
    await page.keyboard.insert_text(body)
    await _type_tags(page, job.tags)
    started = time.monotonic()
    while True:
        _alive(page)
        btn = await _find(page, 'div.form-btns button:has-text("发表")')
        if btn is not None:
            cls = await btn.get_attribute("class") or ""
            if "disabled" not in cls and not await btn.is_disabled():
                break
        if await _find(page, "div.status-msg.error") is not None:
            raise PublishError("微信视频号提示上传出错")
        waited = time.monotonic() - started
        if waited > UPLOAD_TIMEOUT:
            raise PublishError("微信视频号上传超时")
        progress(f"微信视频号：上传视频中…（{int(waited)} 秒）")
        await asyncio.sleep(2)
    progress("微信视频号：视频已上传，填写短标题和声明…")
    st = await _find(page, 'input[placeholder*="短标题"]')
    if st is not None:
        await st.fill(short_title(job.title))
    else:
        notes.append("微信视频号：没找到短标题输入框")
    if job.declaration:
        ok = False
        if await _click_text(page, ["选择视频标注", "视频标注", "添加声明"], exact=False):
            await asyncio.sleep(0.8)
            ok = await _click_text(page, [job.declaration, job.declaration.replace("内容为", "")], exact=False)
            if not ok:
                await page.keyboard.press("Escape")
        if not ok:
            notes.append(f"微信视频号：“视频标注”里没有“{job.declaration}”，没有标注")


async def _channels_submit(page, progress: Progress) -> None:
    deadline = time.monotonic() + 600
    told = False
    while time.monotonic() < deadline:
        _alive(page)
        if "/post/create" not in page.url and "channels.weixin.qq.com/platform" in page.url:
            return
        if await _any_text_visible(page, ["实名验证", "扫码验证"], exact=False) and not told:
            progress("微信视频号要求管理员扫码验证：请在浏览器窗口里完成，之后会自动发表…")
            told = True
        btn = page.get_by_role("button", name="发表", exact=True)
        target = None
        for frame in page.frames:
            b = frame.get_by_role("button", name="发表", exact=True)
            if await _visible(b):
                target = b.first
                break
        if target is None and await _visible(btn):
            target = btn.first
        if target is not None:
            with suppress(Exception):
                await target.click(timeout=3000)
        for _ in range(8):
            await asyncio.sleep(0.5)
            if "/post/create" not in page.url:
                return
    raise PublishError("点了“发表”但页面没有跳转")


BILI_DECLARATIONS = {"内容为个人观点或见解": "个人观点，仅供参考", "内容由AI生成": "含AI生成内容",
                     "内容为转载信息": "内容为转载", "": "内容无需标注"}   # the choices of the 创作声明 list (it is required)
BILI_DONE_TEXT = ["稿件投递成功", "投稿成功", "稿件提交成功"]


async def _bili_dismiss(page) -> None:
    """The creator centre greets with 知道了 / notification dialogs that cover the form."""
    for _ in range(3):
        if not await _click_text(page, ["知道了"], exact=True):
            return
        await asyncio.sleep(0.6)


async def _bili_done(page) -> bool:
    return "upload-manager" in (page.url or "") or bool(await _any_text_visible(page, BILI_DONE_TEXT, exact=False))


async def _bili_fill(page, job: Job, progress: Progress, notes: list[str]) -> None:
    if "upload/video/frame" not in page.url or await _bili_done(page):
        await page.goto(PLATFORMS["bilibili"].start_url, wait_until="domcontentloaded", timeout=90000)
    file_input = await _wait_find(page, 'input[type="file"]', 60, visible=False, what="上传视频的按钮")
    await file_input.set_input_files(job.file)
    progress("B站：上传视频中…")
    title = await _wait_find(page, 'input[placeholder*="稿件标题"]', 180, what="标题输入框")
    await _bili_dismiss(page)
    await title.fill(job.title[:80])
    # 封面 is required and empty at first: take the first of the system's suggestions
    cover = await _wait_find(page, ".group-cards .img-item-cover", 60, what="推荐封面")
    with suppress(Exception):
        await cover.click(timeout=5000)
        await asyncio.sleep(1.5)
        await _click_text(page, ["完成", "确定"], exact=True)   # the cover cropper, when it opens
    # 创作声明 is required: the list has no "none", so "不声明" is 内容无需标注
    want = BILI_DECLARATIONS.get(job.declaration, BILI_DECLARATIONS["内容为个人观点或见解"])
    select = await _find(page, 'input[placeholder*="创作声明"]')
    ok = False
    if select is not None:
        for _ in range(3):
            await select.click()
            await asyncio.sleep(0.8)
            opt = page.get_by_text(want, exact=True)
            if await _visible(opt):
                await opt.first.click(timeout=5000)
                await asyncio.sleep(0.5)
                ok = True
                break
            await _bili_dismiss(page)
    if not ok:
        notes.append(f"B站：没能把创作声明设成“{want}”（这一项必填，发布前要在窗口里选）")
    # topics: replace the tags the site suggested by ours
    if job.tags:
        box = await _find(page, 'input[placeholder*="按回车键Enter创建标签"]')
        if box is not None:
            for _ in range(12):
                x = await _find(page, ".label-item-v2-container svg.close, .label-item-v2-container .close")
                if x is None:
                    break
                with suppress(Exception):
                    await x.click(timeout=2000)
                await asyncio.sleep(0.2)
            for tag in job.tags[:10]:
                await box.click()
                await page.keyboard.insert_text(tag[:20])
                await page.keyboard.press("Enter")
                await asyncio.sleep(0.4)
        else:
            notes.append("B站：没找到标签输入框")
    body = job.description.strip()
    if body:
        editor = await _find(page, ".ql-editor")
        if editor is not None:
            await editor.click()
            await page.keyboard.insert_text(body[:2000])
        else:
            notes.append("B站：没找到简介输入框")
    started = time.monotonic()
    while True:   # the page lets you submit before the upload ends, but the video must be there when it is checked
        _alive(page)
        await _bili_dismiss(page)
        if await _any_text_visible(page, ["上传完成"], exact=False):
            break
        if await _any_text_visible(page, ["上传失败"], exact=False):
            raise PublishError("B站上传失败（网络或代理可能拦了上传）")
        waited = time.monotonic() - started
        if waited > UPLOAD_TIMEOUT:
            raise PublishError("B站上传超时")
        pct = ""
        with suppress(Exception):
            m = re.search(r"(\d{1,3}(?:\.\d+)?)%", await page.evaluate("document.body.innerText"))
            pct = m.group(0) if m else ""
        progress(f"B站：上传视频中… {pct}（{int(waited)} 秒）")
        await asyncio.sleep(2)


async def _bili_submit(page, progress: Progress) -> None:
    deadline = time.monotonic() + 600
    while time.monotonic() < deadline:
        _alive(page)
        if await _bili_done(page):
            return
        await _bili_dismiss(page)
        btn = await _find(page, "span.submit-add")
        if btn is not None:
            with suppress(Exception):
                await btn.click(timeout=3000)
        for _ in range(8):
            await asyncio.sleep(0.5)
            if await _bili_done(page):
                return
    raise PublishError("点了“立即投稿”但没有看到投稿成功的页面（必填项没填完？）")

XHS_DECLARATIONS = {"内容由AI生成": "笔记含AI合成内容"}   # the 内容类型声明 list has no "personal opinion" entry


async def _xhs_btn_attr(page, name: str) -> str:
    try:
        return str(await page.evaluate(
            "n => { const e = document.querySelector('xhs-publish-btn'); return e ? e.getAttribute(n) : null }", name))
    except Exception:
        return "None"


async def _xhs_fill(page, job: Job, progress: Progress, notes: list[str]) -> None:
    if "publish/publish" not in page.url:
        await page.goto(PLATFORMS["xiaohongshu"].start_url, wait_until="domcontentloaded", timeout=90000)
    await _click_text(page, ["上传视频"], exact=True)   # the default tab, but the page may remember 上传图文
    file_input = await _wait_find(page, 'input.upload-input[type="file"], input[type="file"]', 60, visible=False,
                                  what="上传视频的按钮")
    await file_input.set_input_files(job.file)
    progress("小红书：上传视频中…")
    title = await _wait_find(page, 'input[placeholder*="填写标题"]', 180, what="标题输入框")
    await title.fill(job.title[:20])
    editor = await _wait_find(page, ".tiptap.ProseMirror, div.ql-editor", 60, what="正文输入框")
    await editor.click()
    body = job.description.strip()[:900]
    if body:
        await page.keyboard.insert_text(body)
    for tag in job.tags:   # "#tag" opens the topic list: Enter takes the first entry (the exact topic)
        await page.keyboard.insert_text(" ")
        await page.keyboard.type("#" + tag, delay=40)
        await asyncio.sleep(1.8)
        exact = page.locator(".tippy-box").get_by_text("#" + tag, exact=True)
        if await _visible(exact):   # the list starts with more popular topics that merely begin with the tag
            with suppress(Exception):
                await exact.first.click(timeout=3000)
                await asyncio.sleep(0.5)
                continue
        await page.keyboard.press("Enter")
        await asyncio.sleep(0.5)
    started = time.monotonic()
    while True:   # the 发布 button is enabled when the video has been processed
        _alive(page)
        if (await _xhs_btn_attr(page, "submit-disabled") == "false"
                and await _xhs_btn_attr(page, "submit-loading") in ("false", "None")):
            break
        if await _any_text_visible(page, ["上传失败"], exact=False):
            raise PublishError("小红书上传失败（网络或代理可能拦了上传）")
        waited = time.monotonic() - started
        if waited > UPLOAD_TIMEOUT:
            raise PublishError("小红书上传超时")
        progress(f"小红书：上传视频中…（{int(waited)} 秒）")
        await asyncio.sleep(2)
    want = XHS_DECLARATIONS.get(job.declaration, "")
    if want:
        progress(f"小红书：视频已上传，内容类型声明选“{want}”…")
        ok = False
        if await _click_text(page, ["添加内容类型声明"], exact=True):
            await asyncio.sleep(1)
            ok = await _click_text(page, [want], exact=True)
        if not ok:
            with suppress(Exception):
                await page.keyboard.press("Escape")
            notes.append(f"小红书：没能设上“{want}”声明，可以发布前在窗口里手动选")
    elif job.declaration == "内容为转载信息":
        notes.append("小红书：没有“转载”声明项（只有“内容来源声明”），没有设置")


async def _xhs_done(page) -> bool:
    return "publish/success" in (page.url or "") or bool(await _any_text_visible(page, ["发布成功"], exact=False))


async def _xhs_submit(page, progress: Progress) -> None:
    deadline = time.monotonic() + 600
    told = False
    while time.monotonic() < deadline:
        _alive(page)
        if await _xhs_done(page):
            return
        if await _any_text_visible(page, ["获取验证码", "身份验证", "短信验证"], exact=False) and not told:
            progress("小红书要求验证身份：请在浏览器窗口里完成验证，之后会自动发布…")
            told = True
        # <xhs-publish-btn> keeps its buttons in a closed shadow root: 发布 is the right one of the pair
        box = await page.evaluate("() => { const e = document.querySelector('xhs-publish-btn');"
                                  " if (!e) return null; const r = e.getBoundingClientRect();"
                                  " return [r.x + r.width / 2, r.y + r.height / 2] }")
        if box and await _xhs_btn_attr(page, "submit-disabled") == "false":
            with suppress(Exception):
                await page.mouse.click(box[0] + 72, box[1])
        for _ in range(8):
            await asyncio.sleep(0.5)
            if await _xhs_done(page):
                return
    raise PublishError("点了“发布”但没有看到发布成功的页面")

async def _wait_manual(page, key: str, progress: Progress, reason: str) -> str:
    """The user finishes in the window: 'published' when the success page shows, 'closed' otherwise."""
    p = PLATFORMS[key]
    with suppress(Exception):
        await page.bring_to_front()
    progress(f"{p.label}：{reason}\n请在浏览器窗口里检查并点“{'发表' if key == 'channels' else '发布'}”，"
             "完成后会自动继续；也可以直接关掉那个窗口。")
    deadline = time.monotonic() + MANUAL_TIMEOUT
    while time.monotonic() < deadline:
        if page.is_closed():
            return "closed"
        url = page.url or ""
        if key == "bilibili":
            if await _bili_done(page):
                return "published"
        elif key == "xiaohongshu":
            if await _xhs_done(page):
                return "published"
        elif p.success in url or (key == "channels" and "/post/" in url and "/post/create" not in url):
            return "published"
        await asyncio.sleep(1.5)
    return "timeout"


async def publish_one(key: str, job: Job, progress: Progress) -> dict[str, Any]:
    p = PLATFORMS[key]
    notes: list[str] = []
    async with _lock(key):
        async with open_browser(key) as (_ctx, page):
            account = await ensure_login(page, key, progress)
            progress(f"{p.label}：打开发布页…")
            fill = {"douyin": _douyin_fill, "channels": _channels_fill, "bilibili": _bili_fill,
                    "xiaohongshu": _xhs_fill}[key]
            submit = {"douyin": _douyin_submit, "channels": _channels_submit, "bilibili": _bili_submit,
                      "xiaohongshu": _xhs_submit}[key]
            result = "published"
            try:
                await fill(page, job, progress, notes)
                if job.auto_submit:
                    progress(f"{p.label}：发布中…")
                    await submit(page, progress)
                else:
                    result = await _wait_manual(page, key, progress, "已经填好。")
            except PublishError as e:
                if page.is_closed():
                    raise
                shot = await _shot(page, key, "fill")
                notes.append(f"自动操作没完成：{e}" + (f"（截图 {shot}）" if shot else ""))
                result = await _wait_manual(page, key, progress, f"自动操作没完成（{e}）。")
            except Exception as e:  # playwright timeouts and the like
                if page.is_closed():
                    raise PublishError("浏览器窗口被关掉了") from e
                shot = await _shot(page, key, "fill")
                notes.append(f"自动操作出错：{str(e).splitlines()[0][:200]}" + (f"（截图 {shot}）" if shot else ""))
                result = await _wait_manual(page, key, progress, "自动操作出错了。")
            if result == "published":
                write_state(key, last_publish=_now())
                await asyncio.sleep(2)  # let the site finish its requests before the window closes
    return {"platform": key, "label": p.label, "account": account, "result": result, "notes": notes}


RESULT_TEXT = {"published": "已发布", "closed": "窗口已关闭，请到平台后台确认是否发出",
               "timeout": "等待手动发布超时，请到平台后台确认"}


def commentary_report(file: str) -> dict[str, Any]:
    """The report of the commentary run that made `file` ('<film>-解说.mp4' next to '<film>.aicut解说/report.json'); {} if
    the video is not one of ours."""
    p = Path(file)
    stem = re.sub(r"-(主题)?解说$", "", p.stem)
    for rp in (p.parent / f"{stem}.aicut解说" / "report.json", p.parent / f"{stem}.aicut解说" / "theme" / "report.json"):
        with suppress(OSError, ValueError):
            data = json.loads(rp.read_text(encoding="utf-8"))
            if isinstance(data, dict) and data.get("units"):
                return data
    return {}


def episode_text(report: dict[str, Any]) -> tuple[str, float]:
    """(the narration of this episode WITHOUT the 上集回顾, seconds the recap takes at the start of the video).
    A non-first episode opens with the previous episode's ending (role 'recap'): it must not end up in the description
    of this episode."""
    units = [u for u in report.get("units") or [] if isinstance(u, dict)]
    recap = [u for u in units if u.get("role") == "recap"]
    lines = [str(u.get("text") or "").strip() for u in units
             if u.get("kind") == "narr" and u.get("role") != "recap" and str(u.get("text") or "").strip()]
    secs = sum(float(u.get("audio_dur") or 0) + 0.12 for u in recap)
    return "\n".join(lines[:80]), (secs + 1.0 if recap else 0.0)


async def suggest(cfg: Config, file: str = "", context_text: str = "") -> dict[str, Any]:
    """AI title, description and topics for a video, from its subtitles / narration text and a frame."""
    from .commentary.writer import Writer

    frame_at = 1.5
    report = commentary_report(file) if file else {}
    if report:   # our own commentary: its narration without the recap of the previous episode, the frame after the recap
        own, recap_secs = episode_text(report)
        if own:
            context_text = own
        if recap_secs:
            frame_at = recap_secs + 2.0
    frame = None
    if file and Path(file).exists():
        with suppress(Exception):
            from .shortvideo import _frame

            frame = await _frame(cfg, Path(file), work_dir_safe() / "publish-frame.jpg", frame_at)
    text = ("要把一条短视频发到抖音、微信视频号和B站，帮我写发布文案。\n"
            f"视频文件名：{Path(file).stem if file else '（未知）'}\n"
            + (f"视频里的字幕 / 旁白：\n{context_text[:2500]}\n" if context_text.strip() else "")
            + "如果这是剧集的某一集，视频开头可能有“上集回顾 / 前情”：标题、简介和话题只写本集自己的内容，不要写进上一集的剧情。\n"
            + "要求：标题 10-25 字，有吸引力但不标题党，不要书名号和表情；简介 1-2 句；3-5 个话题标签，"
              "常见、贴切，不带 # 号。不要编造视频里没有的事实。\n"
              '输出 JSON：{"title": "...", "description": "...", "tags": ["...", "..."]}')
    content: Any = text
    if frame:
        import base64

        content = [{"type": "text", "text": text + "\n视频的一帧："},
                   {"type": "image_url", "image_url": {
                       "url": "data:image/jpeg;base64," + base64.b64encode(frame.read_bytes()).decode()}}]
    out = await Writer(cfg).ask_json("你是短视频运营，熟悉抖音和视频号。只输出 JSON。", content, vision=bool(frame))
    return {"title": str(out.get("title") or "").strip()[:30],
            "description": str(out.get("description") or "").strip()[:500],
            "tags": parse_tags(out.get("tags") or [])}


async def project_text(sc) -> str:
    """Subtitle text of the open project (for suggest)."""
    if sc is None:
        return ""
    with suppress(Exception):
        subs = await sc.call("subtitles.list", items=True)
        lines: list[str] = []
        for t in subs.get("tracks", []):
            for it in t.get("items", []):
                txt = (it.get("text") or "").strip()
                if txt and (not lines or lines[-1] != txt):
                    lines.append(txt)
        return "\n".join(lines[:80])
    return ""


async def default_output(sc) -> str:
    info = await sc.call("project.info")
    project = info.get("file") or ""
    if project:
        return str(Path(project).with_suffix(".mp4"))
    return str(Path.home() / "Videos" / f"aicut-{time.strftime('%Y%m%d-%H%M%S')}.mp4")


async def publish_video(ctx, cfg: Config, sc, *, file: str = "", platforms: list[str] | None = None,
                        title: str = "", description: str = "", tags: Any = None, declaration: str = DEFAULT_DECLARATION,
                        auto_submit: bool = True, export_first: bool = False) -> dict[str, Any]:
    keys: list[str] = []
    for name in platforms or ["douyin", "channels"]:   # B站 and 小红书 only when asked for
        k = resolve(name).key
        if k not in keys:
            keys.append(k)
    if export_first:
        from .pipelines import export_video

        file = file or await default_output(sc)
        ctx.progress(0, "先导出时间线…")
        sub = _Sub(ctx, 0, 30)
        await export_video(sub, cfg, sc, path=file)
    if not file:
        raise PublishError("请指定要发布的视频文件（或者先导出时间线）")
    path = Path(file)
    if not path.exists():
        raise PublishError(f"找不到视频文件：{file}")
    if path.suffix.lower() not in VIDEO_EXTS:
        raise PublishError(f"不是视频文件：{file}")
    tag_list = parse_tags(tags)
    notes: list[str] = []
    if not title.strip():
        ctx.progress(-1, "AI 写标题和话题…")
        try:
            s = await suggest(cfg, str(path), await project_text(sc))
            title = s["title"]
            description = description or s["description"]
            tag_list = tag_list or s["tags"]
        except Exception as e:
            notes.append(f"AI 写标题失败（{str(e)[:120]}），用了文件名")
        title = title.strip() or path.stem
    job = Job(str(path.resolve()), title.strip(), description or "", tag_list, (declaration or "").strip(), auto_submit)
    results: list[dict[str, Any]] = []
    span = 70 / len(keys)
    for i, key in enumerate(keys):
        base = 30 + span * i

        def progress(msg: str, base=base) -> None:
            ctx.progress(-1 if "扫描" in msg or "浏览器窗口" in msg else base, msg)

        try:
            results.append(await publish_one(key, job, progress))
        except asyncio.CancelledError:
            raise
        except Exception as e:
            results.append({"platform": key, "label": PLATFORMS[key].label, "result": "error",
                            "error": str(e) or type(e).__name__, "notes": []})
    lines = [f"文件：{path.name}", f"标题：{job.title}" + (f"　话题：{' '.join('#' + t for t in job.tags)}" if job.tags else "")]
    for r in results:
        who = f"（{r['account']}）" if r.get("account") else ""
        lines.append(f"{r['label']}{who}：" + (RESULT_TEXT.get(r["result"], r["result"]) if r["result"] != "error"
                                              else "失败：" + r["error"]))
        lines += ["  " + n for n in r.get("notes", [])]
    lines += notes
    if all(r["result"] == "error" for r in results):
        raise PublishError("\n".join(lines))
    return {"summary": "\n".join(lines), "results": results, "file": str(path), "title": job.title,
            "description": job.description, "tags": job.tags}


class _Sub:
    """Maps a sub-step's 0..100 progress into [lo, hi] of the parent task."""

    def __init__(self, ctx, lo: float, hi: float):
        self._ctx, self._lo, self._hi = ctx, lo, hi

    def progress(self, value: float, message: str | None = None) -> None:
        self._ctx.progress(-1 if value < 0 else self._lo + (self._hi - self._lo) * value / 100, message)


async def login_task(ctx, cfg: Config, sc, *, platform_name: str = "", platform: str = "") -> dict[str, Any]:
    key = resolve(platform or platform_name).key
    st = await login(key, lambda m: ctx.progress(-1, m))
    return {"summary": f"{st['label']}：{st['text']}", **st}


__all__ = ["PLATFORMS", "PublishError", "resolve", "status", "check", "login", "logout", "publish_video",
           "suggest", "parse_tags", "short_title", "login_task", "project_text"]
