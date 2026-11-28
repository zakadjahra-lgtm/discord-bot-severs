"""
FalixNodes Discord Bot
Control your FalixNodes servers (start / stop / restart / kill / status) from Discord
and chat with ChatGPT (/ask).

Secrets are read from environment variables or a .env file next to the program:
    DISCORD_TOKEN       - your Discord bot token
    FALIX_API_KEY       - your FalixNodes API key (flx_live_...)
    ALLOWED_USER_IDS    - comma separated Discord user IDs allowed to use the bot
    FREAK_API_KEY / FREAK_PANEL_URL - (optional) FreakHosting game panel (ptlc_ key) for control commands
    MAX_SERVERS_PER_USER / ALLOW_PUBLIC_CREATE - limits for /create-server (default 1 / on)
    OPENAI_API_KEY      - (optional) OpenAI key for /ask; OPENAI_MODEL defaults to gpt-4o-mini
    AUTOSTART           - (optional) set to 0 to disable start-with-Windows
"""

import asyncio
import hashlib
import json
import os
import random
import re
import shutil
import string
import subprocess
import sys
import time
import uuid
from pathlib import Path

import aiohttp
import discord
from discord import app_commands
from dotenv import load_dotenv

# ---------------------------------------------------------------------------
# Config
# ---------------------------------------------------------------------------
if getattr(sys, "frozen", False):
    BASE_DIR = Path(sys.executable).parent  # folder of the .exe
else:
    BASE_DIR = Path(__file__).parent

VERSION = "__VERSION__"  # stamped with the release tag by the GitHub build
GITHUB_REPO = "zakadjahra-lgtm/discord-bot-severs"
# A fixed folder that survives replacing / moving the exe: settings are never lost on update.
CONFIG_DIR = Path(os.getenv("APPDATA") or (Path.home() / ".falixbot")) / "FalixBot"
try:
    CONFIG_DIR.mkdir(parents=True, exist_ok=True)
except OSError:
    CONFIG_DIR = BASE_DIR

ENV_NAMES = [".env", ".env.txt", "env.txt", "env", "config.env"]


def find_env_file():
    for folder in (BASE_DIR, Path.cwd(), CONFIG_DIR):
        for name in ENV_NAMES:
            f = folder / name
            if f.is_file():
                return f
    return None


env_file = find_env_file()
if env_file:
    load_dotenv(env_file, encoding="utf-8-sig")  # utf-8-sig handles Notepad's BOM
    print(f"Loaded settings from: {env_file}")
    try:  # keep a backup copy in a fixed folder so updates / moving the exe never lose settings
        backup = CONFIG_DIR / ".env"
        if env_file.resolve() != backup.resolve() and not backup.exists():
            shutil.copyfile(env_file, backup)
    except OSError:
        pass
else:
    print(f"No .env file found in: {BASE_DIR}")

if not (os.getenv("DISCORD_TOKEN") and os.getenv("FALIX_API_KEY") and os.getenv("ALLOWED_USER_IDS")):
    print("\nSettings are missing. Enter them now (they will be saved to .env next to the program).")
    token = os.getenv("DISCORD_TOKEN") or input("Discord bot token: ").strip()
    key = os.getenv("FALIX_API_KEY") or input("Falix API key (flx_live_...): ").strip()
    uid = os.getenv("ALLOWED_USER_IDS") or input("Your Discord user ID: ").strip()
    try:
        lines = f"DISCORD_TOKEN={token}\nFALIX_API_KEY={key}\nALLOWED_USER_IDS={uid}\n"
        for extra in ("OPENAI_API_KEY", "OPENAI_MODEL", "AUTOSTART"):
            if os.getenv(extra):
                lines += f"{extra}={os.getenv(extra)}\n"
        (CONFIG_DIR / ".env").write_text(lines, encoding="utf-8")
        print(f"Saved to {CONFIG_DIR / '.env'}")
    except OSError as e:
        print(f"Could not save .env ({e}); using values for this run only.")
    os.environ["DISCORD_TOKEN"], os.environ["FALIX_API_KEY"], os.environ["ALLOWED_USER_IDS"] = token, key, uid

DISCORD_TOKEN = os.getenv("DISCORD_TOKEN", "").strip()
FALIX_API_KEY = os.getenv("FALIX_API_KEY", "").strip()
ALLOWED_USER_IDS = {
    int(x) for x in os.getenv("ALLOWED_USER_IDS", "").replace(" ", "").split(",") if x.isdigit()
}
API_BASE = "https://client.falixnodes.net/api/v2"
FREAK_API_KEY = os.getenv("FREAK_API_KEY", "").strip()
FREAK_PANEL_URL = os.getenv("FREAK_PANEL_URL", "https://games.freakhosting.com").strip().rstrip("/")
MAX_SERVERS_PER_USER = int(os.getenv("MAX_SERVERS_PER_USER", "1") or 1)
ALLOW_PUBLIC_CREATE = os.getenv("ALLOW_PUBLIC_CREATE", "1") != "0"
OPENAI_API_KEY = os.getenv("OPENAI_API_KEY", "").strip()
OPENAI_MODEL = os.getenv("OPENAI_MODEL", "gpt-4o-mini").strip()
AI_SYSTEM_PROMPT = os.getenv(
    "AI_SYSTEM_PROMPT", "You are a helpful assistant inside a Discord bot. Reply in the user's language, concisely."
)

if FREAK_API_KEY and not FREAK_API_KEY.startswith("ptlc_"):
    print("WARNING: FREAK_API_KEY does not start with ptlc_ - it is probably not a game-panel key "
          "(create one at games.freakhosting.com/account/api).")

if not DISCORD_TOKEN or not FALIX_API_KEY:
    print("ERROR: DISCORD_TOKEN and FALIX_API_KEY must be set (see .env.example).")
    input("Press Enter to exit...")
    sys.exit(1)

if not ALLOWED_USER_IDS:
    print("ERROR: ALLOWED_USER_IDS is empty. Put your Discord user ID in .env, "
          "otherwise nobody could be trusted to control your servers.")
    input("Press Enter to exit...")
    sys.exit(1)


# ---------------------------------------------------------------------------
# Auto-start with Windows (runs the exe when the PC is turned on)
# ---------------------------------------------------------------------------
def enable_autostart():
    if os.getenv("AUTOSTART", "1") == "0" or not getattr(sys, "frozen", False) or os.name != "nt":
        return
    try:
        import winreg

        key = winreg.OpenKey(
            winreg.HKEY_CURRENT_USER, r"Software\Microsoft\Windows\CurrentVersion\Run", 0, winreg.KEY_ALL_ACCESS
        )
        exe = f'"{sys.executable}"'
        try:
            current, _ = winreg.QueryValueEx(key, "FalixBot")
        except FileNotFoundError:
            current = None
        if current != exe:
            winreg.SetValueEx(key, "FalixBot", 0, winreg.REG_SZ, exe)
            print("Auto-start enabled: the bot will start when Windows starts. (Set AUTOSTART=0 in .env to disable.)")
        winreg.CloseKey(key)
    except Exception as e:
        print(f"Could not enable auto-start: {e}")


enable_autostart()


# ---------------------------------------------------------------------------
# ChatGPT (OpenAI) client
# ---------------------------------------------------------------------------
HISTORY: dict[int, list] = {}  # per-user conversation memory
MAX_HISTORY = 12


async def ask_openai(user_id: int, prompt: str) -> str:
    history = HISTORY.setdefault(user_id, [])
    history.append({"role": "user", "content": prompt})
    del history[:-MAX_HISTORY]
    payload = {
        "model": OPENAI_MODEL,
        "messages": [{"role": "system", "content": AI_SYSTEM_PROMPT}, *history],
    }
    headers = {"Authorization": f"Bearer {OPENAI_API_KEY}"}
    async with aiohttp.ClientSession(headers=headers, timeout=aiohttp.ClientTimeout(total=90)) as session:
        async with session.post("https://api.openai.com/v1/chat/completions", json=payload) as resp:
            body = await resp.json(content_type=None)
            if resp.status >= 400:
                history.pop()
                msg = (body or {}).get("error", {}).get("message", f"HTTP {resp.status}")
                raise RuntimeError(msg)
    answer = body["choices"][0]["message"]["content"].strip()
    history.append({"role": "assistant", "content": answer})
    return answer


# ---------------------------------------------------------------------------
# Falix API client
# ---------------------------------------------------------------------------
class FalixError(Exception):
    def __init__(self, message, code="error", action_url=None):
        super().__init__(message)
        self.code = code
        self.action_url = action_url


async def falix(method: str, path: str, *, idem: bool = False, **kwargs):
    headers = {"Authorization": f"Bearer {FALIX_API_KEY}"}
    if idem:
        headers["Idempotency-Key"] = uuid.uuid4().hex
    async with aiohttp.ClientSession(headers=headers, timeout=aiohttp.ClientTimeout(total=60)) as session:
        async with session.request(method, f"{API_BASE}{path}", **kwargs) as resp:
            try:
                body = await resp.json(content_type=None)
            except Exception:
                body = {}
            if resp.status >= 400:
                err = (body or {}).get("error", {}) if isinstance(body, dict) else {}
                msg = err.get("message") or f"HTTP {resp.status}"
                fields = err.get("errors")
                if fields:
                    msg += " (" + ", ".join(f"{f.get('field')}: {f.get('message')}" for f in fields) + ")"
                raise FalixError(f"{err.get('code', 'error')}: {msg}", err.get("code", "error"), err.get("action_url"))
            return body


def fmt_err(e: FalixError) -> str:
    text = f"❌ {e}"
    if e.action_url:
        text += f"\nافتح هذا الرابط للتحقق ثم أعد المحاولة خلال 5 دقائق:\n{e.action_url}"
    return text[:1900]


def server_id_of(s: dict):
    return s.get("id") or s.get("server_id")


# --- FreakHosting (game panel, Pterodactyl-style client API). Control only: no create/delete/addons ---
FREAK_PREFIX = "fh:"


def is_freak(sid) -> bool:
    return str(sid).startswith(FREAK_PREFIX)


def freak_id(sid) -> str:
    return str(sid)[len(FREAK_PREFIX):]


async def _freak_request(method: str, path: str, text: bool = False, **kwargs):
    headers = {
        "Authorization": f"Bearer {FREAK_API_KEY}",
        "Accept": "Application/vnd.pterodactyl.v1+json",
        "Content-Type": "application/json",
    }
    url = f"{FREAK_PANEL_URL}/api/client{path}"
    async with aiohttp.ClientSession(headers=headers, timeout=aiohttp.ClientTimeout(total=60)) as session:
        async with session.request(method, url, **kwargs) as resp:
            if resp.status >= 400:
                try:
                    body = await resp.json(content_type=None)
                    err = ((body or {}).get("errors") or [{}])[0]
                except Exception:
                    err = {}
                hint = " (المفتاح غير صالح للوحة الألعاب؟ لازم يبدأ بـ ptlc_)" if resp.status in (401, 403) else ""
                raise FalixError(
                    f"FreakHosting {err.get('code', 'error')}: {err.get('detail') or f'HTTP {resp.status}'}{hint}",
                    err.get("code", "error"),
                )
            if text:
                return await resp.text()
            try:
                return await resp.json(content_type=None)
            except Exception:
                return {}


async def srv_power(sid, signal: str):
    if is_freak(sid):
        await _freak_request("POST", f"/servers/{freak_id(sid)}/power", json={"signal": signal})
    else:
        await falix("POST", f"/servers/{sid}/power", json={"signal": signal})


async def srv_status(sid) -> dict:
    """Returns {"data": {"state": ...}} for both hosts."""
    if is_freak(sid):
        body = await _freak_request("GET", f"/servers/{freak_id(sid)}/resources")
        return {"data": {"state": (body.get("attributes") or {}).get("current_state", "unknown")}}
    return await falix("GET", f"/servers/{sid}/status")


async def srv_command(sid, command: str):
    if is_freak(sid):
        await _freak_request("POST", f"/servers/{freak_id(sid)}/command", json={"command": command})
    else:
        await falix("POST", f"/servers/{sid}/commands", json={"command": command})


async def srv_log(sid, lines: int = 25) -> list:
    if is_freak(sid):
        txt = await _freak_request(
            "GET", f"/servers/{freak_id(sid)}/files/contents", text=True, params={"file": "/logs/latest.log"}
        )
        return txt.splitlines()[-lines:]
    body = await falix("GET", f"/servers/{sid}/console/log", params={"lines": lines})
    return [str(x) for x in ((body.get("data") or {}).get("lines") or [])]


async def list_servers():
    out = []
    tag = bool(FREAK_API_KEY)
    try:
        body = await falix("GET", "/servers", params={"limit": 100})
        for s in body.get("data", []):
            if tag:
                s = dict(s, name=f"{s.get('name', '?')} • Falix")
            out.append(s)
    except FalixError:
        if not FREAK_API_KEY:
            raise
    if FREAK_API_KEY:
        try:
            body = await _freak_request("GET", "", params={"per_page": 100})
            for item in body.get("data", []):
                a = item.get("attributes", {})
                out.append({"id": FREAK_PREFIX + str(a.get("identifier")), "name": f"{a.get('name', '?')} • Freak"})
        except FalixError as e:
            print(f"[freakhosting] {e}")
    return out


# ---------------------------------------------------------------------------
# Ownership (who created which server) - saved in servers.json next to the exe
# ---------------------------------------------------------------------------
DATA_FILE = CONFIG_DIR / "servers.json"
try:
    if not DATA_FILE.exists() and (BASE_DIR / "servers.json").exists():
        shutil.copyfile(BASE_DIR / "servers.json", DATA_FILE)
except OSError:
    pass


def load_data() -> dict:
    try:
        d = json.loads(DATA_FILE.read_text(encoding="utf-8"))
        d.setdefault("servers", {})
        return d
    except Exception:
        return {"servers": {}}


def save_data():
    try:
        DATA_FILE.write_text(json.dumps(DATA, ensure_ascii=False, indent=2), encoding="utf-8")
    except OSError as e:
        print(f"Could not save {DATA_FILE}: {e}")


DATA = load_data()


def is_admin(uid: int) -> bool:
    return uid in ALLOWED_USER_IDS


def owns(uid: int, sid) -> bool:
    return DATA["servers"].get(str(sid), {}).get("owner") == uid


def can_control(uid: int, sid) -> bool:
    return is_admin(uid) or owns(uid, sid)


async def accessible_servers(uid: int):
    servers = await list_servers()
    return servers if is_admin(uid) else [s for s in servers if owns(uid, server_id_of(s))]


# ---------------------------------------------------------------------------
# Bot
# ---------------------------------------------------------------------------
class Bot(discord.Client):
    def __init__(self):
        super().__init__(intents=discord.Intents.default())
        self.tree = app_commands.CommandTree(self)

    async def setup_hook(self):
        await self.tree.sync()
        spawn(watchdog())
        spawn(update_loop())


bot = Bot()
TASKS: set = set()  # keeps background tasks alive


def spawn(coro):
    t = asyncio.create_task(coro)
    TASKS.add(t)
    t.add_done_callback(TASKS.discard)


async def server_autocomplete(interaction: discord.Interaction, current: str):
    try:
        servers = await accessible_servers(interaction.user.id)
    except Exception:
        return []
    out = []
    for s in servers:
        name = s.get("name") or str(server_id_of(s))
        if current.lower() in name.lower():
            out.append(app_commands.Choice(name=name[:100], value=str(server_id_of(s))))
    return out[:25]


async def deny(interaction: discord.Interaction, text: str = "⛔ ليس لديك صلاحية على هذا السيرفر."):
    if interaction.response.is_done():
        await interaction.followup.send(text, ephemeral=True)
    else:
        await interaction.response.send_message(text, ephemeral=True)


@bot.tree.command(name="servers", description="عرض سيرفراتك")
async def servers_cmd(interaction: discord.Interaction):
    await interaction.response.defer(ephemeral=True)
    try:
        servers = await accessible_servers(interaction.user.id)
    except FalixError as e:
        await interaction.followup.send(fmt_err(e))
        return
    if not servers:
        await interaction.followup.send("لا توجد سيرفرات. أنشئ واحداً بأمر /create-server")
        return
    lines = [f"• **{s.get('name', '?')}** — `{server_id_of(s)}`" for s in servers]
    await interaction.followup.send("\n".join(lines)[:1900])


async def power(interaction: discord.Interaction, server: str, signal: str, emoji: str):
    if not can_control(interaction.user.id, server):
        await deny(interaction)
        return
    await interaction.response.defer(ephemeral=True)
    try:
        await srv_power(server, signal)
    except FalixError as e:
        await interaction.followup.send(fmt_err(e))
        return
    note = ""
    info = DATA["servers"].get(str(server))
    if signal in ("stop", "kill") and info and info.get("keepalive"):
        info["keepalive"] = False
        save_data()
        note = "\n(أُوقفت المراقبة التلقائية حتى لا يعيد البوت تشغيله. فعّلها بـ /keepalive)"
    await interaction.followup.send(f"{emoji} تم إرسال أمر **{signal}** للسيرفر `{server}`.{note}")


@bot.tree.command(name="start", description="تشغيل سيرفر")
@app_commands.describe(server="اختر السيرفر")
@app_commands.autocomplete(server=server_autocomplete)
async def start_cmd(interaction: discord.Interaction, server: str):
    await power(interaction, server, "start", "🟢")


@bot.tree.command(name="stop", description="إيقاف سيرفر")
@app_commands.describe(server="اختر السيرفر")
@app_commands.autocomplete(server=server_autocomplete)
async def stop_cmd(interaction: discord.Interaction, server: str):
    await power(interaction, server, "stop", "🔴")


@bot.tree.command(name="restart", description="إعادة تشغيل سيرفر")
@app_commands.describe(server="اختر السيرفر")
@app_commands.autocomplete(server=server_autocomplete)
async def restart_cmd(interaction: discord.Interaction, server: str):
    await power(interaction, server, "restart", "🔄")


@bot.tree.command(name="kill", description="إجبار السيرفر على الإغلاق")
@app_commands.describe(server="اختر السيرفر")
@app_commands.autocomplete(server=server_autocomplete)
async def kill_cmd(interaction: discord.Interaction, server: str):
    await power(interaction, server, "kill", "💀")


@bot.tree.command(name="status", description="حالة السيرفر")
@app_commands.describe(server="اختر السيرفر")
@app_commands.autocomplete(server=server_autocomplete)
async def status_cmd(interaction: discord.Interaction, server: str):
    if not can_control(interaction.user.id, server):
        await deny(interaction)
        return
    await interaction.response.defer(ephemeral=True)
    try:
        body = await srv_status(server)
    except FalixError as e:
        await interaction.followup.send(fmt_err(e))
        return
    state = body.get("data", {}).get("state", "unknown")
    await interaction.followup.send(f"📊 حالة السيرفر `{server}`: **{state}**")


# ---------------------------------------------------------------------------
# /create-server : edition -> premium/cracked -> name + username -> build
# ---------------------------------------------------------------------------
JAVA_NAME = re.compile(r"^[A-Za-z0-9_]{3,16}$")
BEDROCK_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9 ]{0,14}$")


def full_address(addr: str) -> str:
    """Falix gives the subdomain label; the default zone is falixsrv.me."""
    return addr if "." in addr else f"{addr}.falixsrv.me"


def make_subdomain(name: str) -> str:
    base = re.sub(r"[^a-z0-9]", "", name.lower())[:18] or "mc"
    return (base + "".join(random.choices(string.ascii_lowercase + string.digits, k=5)))[:30]


async def wait_state(server_id, wanted=("running",), timeout=300) -> bool:
    end = time.time() + timeout
    while time.time() < end:
        try:
            st = (await falix("GET", f"/servers/{server_id}/status")).get("data", {}).get("state")
            if st in wanted:
                return True
        except FalixError:
            pass
        await asyncio.sleep(6)
    return False


async def wait_ready(server_id, timeout=240) -> bool:
    """Wait until the console log says the game server finished loading."""
    markers = ("Done (", "Done!", "Server started", "For help, type")
    end = time.time() + timeout
    while time.time() < end:
        try:
            body = await falix("GET", f"/servers/{server_id}/console/log", params={"lines": 40})
            lines = (body.get("data") or {}).get("lines") or []
            if any(m in str(line) for line in lines for m in markers):
                return True
        except FalixError:
            pass
        await asyncio.sleep(8)
    return False


async def dm(uid: int, text: str):
    try:
        user = await bot.fetch_user(uid)
        await user.send(text[:1900])
    except Exception:
        pass


async def power_with_retry(server_id, signal, say, timeout=420, notify=None):
    """Free-plan starts may need a quick verification: show the link and keep retrying."""
    end = time.time() + timeout
    warned = False
    while time.time() < end:
        try:
            await falix("POST", f"/servers/{server_id}/power", json={"signal": signal})
            return
        except FalixError as e:
            if e.code in ("verification_required", "approval_required", "approval_pending") and e.action_url:
                if not warned:
                    msg = f"🔐 يطلب Falix تحققاً سريعاً. افتح الرابط وأكمله (وسأعيد المحاولة تلقائياً):\n{e.action_url}"
                    await say(msg)
                    if notify:
                        await notify(msg)
                    warned = True
            elif e.code not in ("conflict", "server_installing", "node_busy", "rate_limit_exceeded", "upstream_error", "service_unavailable"):
                raise
        await asyncio.sleep(15)
    raise FalixError("انتهت مهلة تشغيل السيرفر", "timeout")


async def console(server_id, command: str):
    await srv_command(server_id, command)


VERSION_RE = re.compile(r"\d+\.\d+(?:\.\d+)?")
SOFTWARE_LABELS = {
    "vanilla": "عادي (Vanilla)",
    "paperspigot": "إضافات (Paper)",
    "fabric": "مودات (Fabric)",
    "forge": "مودات (Forge)",
    "neoforge": "مودات (NeoForge)",
    "quilt": "مودات (Quilt)",
    "spigot": "إضافات (Spigot)",
    "purpur": "إضافات (Purpur)",
    "folia": "إضافات (Folia)",
}


def collect_versions(node) -> list:
    """Find every version-looking string (as a value or a key) in the catalogue, newest first."""
    found = set()

    def walk(x):
        if isinstance(x, str):
            if VERSION_RE.fullmatch(x):
                found.add(x)
        elif isinstance(x, list):
            for i in x:
                walk(i)
        elif isinstance(x, dict):
            for k, v in x.items():
                walk(k)
                walk(v)

    walk(node)
    return sorted(found, key=lambda v: tuple(int(n) for n in v.split(".")), reverse=True)


async def install_software(server_id, software: str, version: str, say) -> str:
    """Install Paper/Fabric/Forge (+ version) on a fresh server. Returns the installed version."""
    if not version:
        cat = (await falix("GET", f"/servers/{server_id}/software/versions", params={"software": software})).get("data")
        versions = collect_versions(cat)
        if not versions:
            raise FalixError("لم أستطع قراءة قائمة الإصدارات من Falix. اكتب الإصدار يدوياً (مثل 1.21.4).", "no_versions")
        version = versions[0]
    await say(f"⏳ تثبيت **{SOFTWARE_LABELS.get(software, software)}** إصدار **{version}**...")
    job = (await falix("POST", f"/servers/{server_id}/software/install", idem=True,
                       json={"software": software, "version": version})).get("data", {})
    job_id = job.get("job_id")
    end = time.time() + 900
    while time.time() < end:
        await asyncio.sleep(6)
        j = (await falix("GET", f"/servers/{server_id}/software/installations/{job_id}")).get("data", {})
        state = j.get("state")
        if state == "completed":
            return version
        if state in ("failed", "timed_out"):
            raise FalixError(f"فشل تثبيت البرنامج: {j.get('error') or j.get('message') or state}", "software_failed")
        await say(f"⏳ تثبيت {software} {version}: {j.get('progress', 0)}% — {j.get('message', '')}")
    raise FalixError("انتهت مهلة تثبيت البرنامج", "timeout")


CREATING = 0  # running create-server flows; auto-update waits for them


async def create_flow(*args, **kwargs):
    global CREATING
    CREATING += 1
    try:
        await _create_flow(*args, **kwargs)
    finally:
        CREATING -= 1


async def _create_flow(
    interaction: discord.Interaction, edition: str, mode: str, name: str, player: str,
    software: str = "vanilla", version: str = "",
):
    uid = interaction.user.id

    async def say(text: str):
        try:
            await interaction.edit_original_response(content=text[:1900])
        except Exception:
            pass

    try:
        owned = [k for k, v in DATA["servers"].items() if v.get("owner") == uid]
        if not is_admin(uid) and len(owned) >= MAX_SERVERS_PER_USER:
            await say(f"⛔ وصلت للحد الأقصى ({MAX_SERVERS_PER_USER}) من السيرفرات.")
            return
        subdomain = make_subdomain(name)
        await say("⏳ جارٍ إنشاء السيرفر...")
        created = await falix(
            "POST",
            "/servers",
            idem=True,
            json={
                "name": name,
                "subdomain": subdomain,
                "application": {"slug": "minecraft-java" if edition == "java" else "minecraft-bedrock"},
                "plan": {"type": "free"},
                "eula_accepted": True,
                "visibility": "private",
            },
        )
        job_id = created["data"]["job_id"]
        server_id, address, last = None, subdomain, ""
        end = time.time() + 720
        while time.time() < end:
            await asyncio.sleep(6)
            job = (await falix("GET", f"/account/servers/create-jobs/{job_id}"))["data"]
            status = job.get("status")
            if status != last:
                await say(f"⏳ إنشاء السيرفر... الحالة: **{status}**")
                last = status
            if status == "failed":
                await say(f"❌ فشل إنشاء السيرفر: {job.get('error') or 'سبب غير معروف'}")
                return
            if status == "ready":
                server_id = (job.get("server") or {}).get("id")
                address = full_address(job.get("subdomain") or subdomain)
                break
        if not server_id:
            await say("⌛ استغرق الإنشاء وقتاً طويلاً. افحص /servers بعد قليل.")
            return

        DATA["servers"][str(server_id)] = {
            "owner": uid, "name": name, "edition": edition, "mode": mode, "player": player, "address": address,
            "software": software if edition == "java" else "bedrock", "version": version,
        }
        save_data()

        if edition == "java" and (software != "vanilla" or version):
            try:
                installed = await install_software(server_id, software, version, say)
                DATA["servers"][str(server_id)]["software"] = software
                DATA["servers"][str(server_id)]["version"] = installed
                save_data()
                version = installed
            except FalixError as e:
                await say(f"⚠️ {e}\nسأكمل بالبرنامج الافتراضي.")
                DATA["servers"][str(server_id)]["software"] = "vanilla"
                software = "vanilla"
                await asyncio.sleep(4)

        await say("✅ تم إنشاء السيرفر. جارٍ تشغيله لأول مرة (قد يأخذ دقائق)...")
        await power_with_retry(server_id, "start", say, notify=lambda t: dm(uid, t))
        await wait_state(server_id)
        await say("⏳ السيرفر يعمل، ننتظر اكتمال التحميل...")
        await wait_ready(server_id)

        online = "true" if mode == "premium" else "false"
        current = None
        try:  # restart (= another free-plan start / verification) only when the value really has to change
            props = (await falix("GET", f"/servers/{server_id}/properties")).get("data", [])
            current = next((p.get("value") for p in props if p.get("key") == "online-mode"), None)
        except FalixError:
            pass
        if current != online:
            await say(f"⚙️ ضبط `online-mode={online}` ({'Online' if mode == 'premium' else 'Offline'}) وإعادة التشغيل...")
            await falix("PUT", f"/servers/{server_id}/properties", json={"properties": {"online-mode": online}})
            await power_with_retry(server_id, "restart", say, notify=lambda t: dm(uid, t))
            await asyncio.sleep(10)
            await wait_state(server_id)
            await wait_ready(server_id)

        await say("👤 تسجيلك في قائمة اللاعبين وإعطاؤك الأونر...")
        if edition == "java":
            cmds = ["whitelist on", f"whitelist add {player}", f"op {player}"]
        else:
            cmds = ["allowlist on", f'allowlist add "{player}"']
        failed = []
        for c in cmds:
            try:
                await console(server_id, c)
            except FalixError:
                failed.append(c)
            await asyncio.sleep(2)

        kind = "Java 💻" if edition == "java" else "Bedrock 📱"
        text = (
            f"🎉 **سيرفرك جاهز!**\n"
            f"• الاسم: **{name}** (`{server_id}`)\n• النوع: {kind} — {'أصلي (Online Mode)' if mode == 'premium' else 'مكرك (Offline Mode)'}\n"
            f"• البرنامج: {SOFTWARE_LABELS.get(software, 'Bedrock')}" + (f" {version}" if version else "") + "\n"
            f"• اللاعب: `{player}`\n• العنوان: `{address}`\n"
            f"أنت الآن مالك السيرفر في البوت: تحكم به بـ /start /stop /restart /status، وأضف `/plugins` و`/mods`."
        )
        if edition == "bedrock":
            text += "\n⚠️ في Bedrock تُسجَّل في قائمة السماح فقط. صلاحية الأونر تحتاج دخولك اللعبة أولاً. راجع المنفذ (Port) في لوحة Falix."
        if failed:
            text += "\n⚠️ تعذّر تنفيذ: " + ", ".join(f"`{c}`" for c in failed) + " (نفّذها من الكونسول)."
        await say(text)
        try:
            await interaction.followup.send(embed=await panel_embed(server_id), view=PanelView(server_id), ephemeral=True)
        except Exception:
            pass
    except FalixError as e:
        await say(fmt_err(e))
    except Exception as e:  # noqa: BLE001
        await say(f"❌ خطأ غير متوقع: {e}")


class CreateModal(discord.ui.Modal):
    def __init__(self, edition: str, mode: str, software: str = "vanilla"):
        super().__init__(title="إنشاء سيرفر ماين كرافت")
        self.edition, self.mode, self.software = edition, mode, software
        self.server_name = discord.ui.TextInput(label="اسم السيرفر (3-24 حرف)", min_length=3, max_length=24)
        if edition == "java":
            label = "اسم حساب ماين كرافت (مايكروسوت)" if mode == "premium" else "اسمك في اللعبة (أي اسم)"
        else:
            label = "Gamertag (حساب Xbox)" if mode == "premium" else "اسمك في اللعبة (أي اسم)"
        self.username = discord.ui.TextInput(label=label, min_length=1, max_length=16)
        self.add_item(self.server_name)
        self.add_item(self.username)
        self.version = None
        if edition == "java":
            self.version = discord.ui.TextInput(
                label="إصدار ماين كرافت (مثال 1.21.4)", placeholder="اتركه فارغاً لأحدث إصدار",
                required=False, max_length=10,
            )
            self.add_item(self.version)

    async def on_submit(self, interaction: discord.Interaction):
        name = re.sub(r"[^\w \-]", "", self.server_name.value, flags=re.UNICODE).strip()
        player = self.username.value.strip()
        pattern = JAVA_NAME if self.edition == "java" else BEDROCK_NAME
        if len(name) < 3:
            await interaction.response.send_message("⚠️ اسم السيرفر غير صالح.", ephemeral=True)
            return
        if not pattern.fullmatch(player):
            hint = "حروف إنجليزية وأرقام و _ فقط (3-16)" if self.edition == "java" else "حروف إنجليزية وأرقام ومسافات (حتى 15)"
            await interaction.response.send_message(f"⚠️ اسم اللاعب غير صالح: {hint}", ephemeral=True)
            return
        version = (self.version.value.strip() if self.version else "")
        if version and not VERSION_RE.fullmatch(version):
            await interaction.response.send_message("⚠️ الإصدار غير صالح. اكتب مثل 1.21.4 أو اتركه فارغاً.", ephemeral=True)
            return
        await interaction.response.defer(ephemeral=True)
        spawn(create_flow(interaction, self.edition, self.mode, name, player, self.software, version))


class OwnedView(discord.ui.View):
    def __init__(self, owner_id: int):
        super().__init__(timeout=300)
        self.owner_id = owner_id

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        return interaction.user.id == self.owner_id


class SoftwareView(OwnedView):
    def __init__(self, owner_id: int, mode: str):
        super().__init__(owner_id)
        self.mode = mode
        rows = [
            [("vanilla", "عادي", discord.ButtonStyle.secondary), ("paperspigot", "Paper 🧩", discord.ButtonStyle.primary),
             ("purpur", "Purpur 🧩", discord.ButtonStyle.primary), ("spigot", "Spigot 🧩", discord.ButtonStyle.primary),
             ("folia", "Folia 🧩", discord.ButtonStyle.primary)],
            [("fabric", "Fabric 📦", discord.ButtonStyle.success), ("forge", "Forge 🔨", discord.ButtonStyle.success),
             ("neoforge", "NeoForge 🔨", discord.ButtonStyle.success), ("quilt", "Quilt 📦", discord.ButtonStyle.success)],
        ]
        for row, items in enumerate(rows):
            for key, label, style in items:
                btn = discord.ui.Button(label=label, style=style, row=row)
                btn.callback = self._make_cb(key)
                self.add_item(btn)

    def _make_cb(self, software: str):
        async def cb(interaction: discord.Interaction):
            await interaction.response.send_modal(CreateModal("java", self.mode, software))
        return cb


class ModeView(OwnedView):
    def __init__(self, owner_id: int, edition: str):
        super().__init__(owner_id)
        self.edition = edition

    async def _next(self, interaction: discord.Interaction, mode: str):
        if self.edition == "java":
            await interaction.response.edit_message(
                content="اختر **نوع السيرفر**:\n• عادي: بدون إضافات\n• Paper / Purpur / Spigot / Folia: للإضافات (Plugins)\n• Fabric / Forge / NeoForge / Quilt: للمودات (Mods)",
                view=SoftwareView(self.owner_id, mode),
            )
        else:
            await interaction.response.send_modal(CreateModal("bedrock", mode))

    @discord.ui.button(label="أصلي (Online Mode) ✅", style=discord.ButtonStyle.success)
    async def premium(self, interaction: discord.Interaction, button: discord.ui.Button):
        await self._next(interaction, "premium")

    @discord.ui.button(label="مكرك (Offline Mode) 🏴‍☠️", style=discord.ButtonStyle.secondary)
    async def cracked(self, interaction: discord.Interaction, button: discord.ui.Button):
        await self._next(interaction, "cracked")


class EditionView(OwnedView):
    @discord.ui.button(label="كمبيوتر (Java) 💻", style=discord.ButtonStyle.primary)
    async def java(self, interaction: discord.Interaction, button: discord.ui.Button):
        await interaction.response.edit_message(
            content="هل حسابك **أصلي** (مايكروسوت) أم **مكرك**؟", view=ModeView(self.owner_id, "java")
        )

    @discord.ui.button(label="جوال (Bedrock) 📱", style=discord.ButtonStyle.primary)
    async def bedrock(self, interaction: discord.Interaction, button: discord.ui.Button):
        await interaction.response.edit_message(
            content="هل حسابك **أصلي** (Xbox/مايكروسوت) أم **مكرك**؟", view=ModeView(self.owner_id, "bedrock")
        )


@bot.tree.command(name="create-server", description="إنشاء سيرفر ماين كرافت جديد")
async def create_server_cmd(interaction: discord.Interaction):
    uid = interaction.user.id
    if not is_admin(uid) and not ALLOW_PUBLIC_CREATE:
        await deny(interaction, "⛔ إنشاء السيرفرات غير متاح لك.")
        return
    await interaction.response.send_message(
        "هل تلعب من **كمبيوتر (Java)** أم **جوال (Bedrock)**؟", view=EditionView(uid), ephemeral=True
    )


# ---------------------------------------------------------------------------
# /plugins and /mods : search -> pick -> install -> restart
# ---------------------------------------------------------------------------
class AddonSelect(discord.ui.Select):
    def __init__(self, results: list, server: str, owner_id: int):
        self.results, self.server, self.owner_id = results, server, owner_id
        options = [
            discord.SelectOption(
                label=r.get("name", "?")[:100],
                description=f"{r.get('author', '?')} • {r.get('downloads', 0):,} تنزيل"[:100],
                value=str(i),
            )
            for i, r in enumerate(results[:9])
        ]
        super().__init__(placeholder="اختر ما تريد تثبيته", options=options)

    async def callback(self, interaction: discord.Interaction):
        if interaction.user.id != self.owner_id:
            await interaction.response.send_message("⛔ ليس لك.", ephemeral=True)
            return
        r = self.results[int(self.values[0])]
        await interaction.response.edit_message(content=f"⏳ جارٍ تثبيت **{r.get('name')}**...", view=None)
        try:
            payload = {"source": r["source"], "project_id": r["id"]}
            if r.get("project_type") in ("mod", "plugin", "datapack"):
                payload["kind"] = r["project_type"]
            meta = DATA["servers"].get(str(self.server), {})
            if r.get("project_type") == "mod" and meta.get("software") in ("fabric", "forge", "neoforge", "quilt"):
                payload["loader"] = meta["software"]
            if meta.get("version"):
                payload["mc_version"] = meta["version"]
            res = (await falix("POST", f"/servers/{self.server}/addons/install", json=payload, idem=True)).get("data", {})
            if not res.get("success"):
                why = res.get("message") or res.get("mode") or "فشل التثبيت"
                if res.get("mode") == "no-version":
                    why += "\nلا توجد نسخة متوافقة مع برنامج السيرفر (المودات تحتاج Fabric/Forge، والإضافات تحتاج Paper/Spigot)."
                await interaction.edit_original_response(content=f"❌ {why}"[:1900])
                return
            deps = res.get("deps_resolved", 0)
            done = f"✅ تم تثبيت **{r.get('name')}**" + (f" (+{deps} اعتمادية)" if deps else "")
            if meta.get("autorestart", True):
                await interaction.edit_original_response(content=done + "\n🔄 جارٍ إعادة تشغيل السيرفر...")
                await falix("POST", f"/servers/{self.server}/power", json={"signal": "restart"})
                await interaction.edit_original_response(content=done + "\nوأُعيد تشغيل السيرفر. انتظر دقيقة حتى يعمل.")
            else:
                await interaction.edit_original_response(content=done + "\nأعد تشغيل السيرفر بنفسك ليعمل (التشغيل التلقائي متوقف).")
        except FalixError as e:
            await interaction.edit_original_response(content=fmt_err(e))


async def addon_command(interaction: discord.Interaction, server: str, name: str, kind: str):
    if not can_control(interaction.user.id, server):
        await deny(interaction)
        return
    if is_freak(server):
        await deny(interaction, "⚠️ الإضافات والمودات عبر البوت غير مدعومة على FreakHosting (Falix فقط).")
        return
    await interaction.response.defer(ephemeral=True)
    info = DATA["servers"].get(str(server), {})
    search_type = "bedrock" if info.get("edition") == "bedrock" else kind
    try:
        body = await falix("GET", f"/servers/{server}/addons/search", params={"type": search_type, "query": name})
    except FalixError as e:
        await interaction.followup.send(fmt_err(e))
        return
    results = body.get("data", [])
    if not results:
        await interaction.followup.send(f"لم أجد نتائج لـ **{name}**.")
        return
    view = discord.ui.View(timeout=300)
    view.add_item(AddonSelect(results, server, interaction.user.id))
    await interaction.followup.send(f"نتائج البحث عن **{name}**:", view=view)


@bot.tree.command(name="plugins", description="تثبيت إضافة (Plugin) على سيرفرك")
@app_commands.describe(server="اختر السيرفر", name="اسم الإضافة")
@app_commands.autocomplete(server=server_autocomplete)
async def plugins_cmd(interaction: discord.Interaction, server: str, name: str):
    await addon_command(interaction, server, name, "plugins")


@bot.tree.command(name="mods", description="تثبيت مود (Mod) على سيرفرك")
@app_commands.describe(server="اختر السيرفر", name="اسم المود")
@app_commands.autocomplete(server=server_autocomplete)
async def mods_cmd(interaction: discord.Interaction, server: str, name: str):
    await addon_command(interaction, server, name, "mods")


# ---------------------------------------------------------------------------
# Control panel (/panel): buttons to control and touch the server
# ---------------------------------------------------------------------------
STATE_COLORS = {"running": 0x2ECC71, "starting": 0xF1C40F, "stopping": 0xE67E22, "offline": 0xE74C3C}


async def tail_log(server_id, lines=25) -> str:
    rows = await srv_log(server_id, lines)
    text = "\n".join(rows).strip() or "(السجل فارغ)"
    return text[-1700:]


async def panel_embed(server_id) -> discord.Embed:
    info = DATA["servers"].get(str(server_id), {})
    state, extra = "unknown", ""
    try:
        st = (await srv_status(server_id)).get("data", {})
        state = st.get("state", "unknown")
        if st.get("lifecycle_status"):
            extra = f"\nالمرحلة: {st['lifecycle_status']}"
    except FalixError as e:
        extra = f"\n⚠️ {e}"
    e = discord.Embed(title=f"🎛️ {info.get('name') or server_id}", color=STATE_COLORS.get(state, 0x95A5A6))
    e.add_field(name="الحالة", value=f"**{state}**{extra}", inline=True)
    if info.get("address"):
        e.add_field(name="العنوان (IP)", value=f"`{full_address(info['address'])}`", inline=True)
    if info.get("edition"):
        kind = "Java" if info["edition"] == "java" else "Bedrock"
        e.add_field(name="النوع", value=f"{kind} • {'أصلي' if info.get('mode') == 'premium' else 'Cracked'}", inline=True)
    if info.get("software"):
        e.add_field(name="البرنامج", value=f"{SOFTWARE_LABELS.get(info['software'], info['software'])} {info.get('version') or ''}".strip(), inline=True)
    e.add_field(name="ريستارت بعد التثبيت", value="نعم ✅" if info.get("autorestart", True) else "لا", inline=True)
    e.add_field(name="مراقبة تلقائية", value="مفعّلة ✅" if info.get("keepalive") else "متوقفة", inline=True)
    e.set_footer(text=f"ID: {server_id}")
    return e


class ConsoleModal(discord.ui.Modal):
    def __init__(self, server_id):
        super().__init__(title="أمر كونسول")
        self.server_id = server_id
        self.cmd = discord.ui.TextInput(label="الأمر (بدون /)", max_length=200)
        self.add_item(self.cmd)

    async def on_submit(self, interaction: discord.Interaction):
        if not can_control(interaction.user.id, self.server_id):
            await deny(interaction)
            return
        await interaction.response.defer(ephemeral=True)
        command = self.cmd.value.strip().lstrip("/")
        try:
            await console(self.server_id, command)
            await asyncio.sleep(3)
            out = await tail_log(self.server_id, 12)
        except FalixError as e:
            await interaction.followup.send(fmt_err(e))
            return
        await interaction.followup.send(f"⌨️ `{command}`\n```\n{out}\n```"[:1950], ephemeral=True)


class AddonModal(discord.ui.Modal):
    def __init__(self, server_id, kind):
        super().__init__(title="بحث عن إضافة" if kind == "plugins" else "بحث عن مود")
        self.server_id, self.kind = server_id, kind
        self.q = discord.ui.TextInput(label="الاسم", max_length=60)
        self.add_item(self.q)

    async def on_submit(self, interaction: discord.Interaction):
        await addon_command(interaction, str(self.server_id), self.q.value.strip(), self.kind)


class PanelView(discord.ui.View):
    def __init__(self, server_id):
        super().__init__(timeout=900)
        self.server_id = server_id

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if can_control(interaction.user.id, self.server_id):
            return True
        await deny(interaction)
        return False

    async def _power(self, interaction: discord.Interaction, signal: str):
        await interaction.response.defer()
        try:
            await srv_power(self.server_id, signal)
        except FalixError as e:
            await interaction.followup.send(fmt_err(e), ephemeral=True)
            return
        info = DATA["servers"].get(str(self.server_id))
        if signal in ("stop", "kill") and info and info.get("keepalive"):
            info["keepalive"] = False
            save_data()
        await asyncio.sleep(2)
        await interaction.edit_original_response(embed=await panel_embed(self.server_id), view=self)

    @discord.ui.button(label="تشغيل", emoji="🟢", style=discord.ButtonStyle.success, row=0)
    async def b_start(self, interaction, button):
        await self._power(interaction, "start")

    @discord.ui.button(label="إيقاف", emoji="🔴", style=discord.ButtonStyle.danger, row=0)
    async def b_stop(self, interaction, button):
        await self._power(interaction, "stop")

    @discord.ui.button(label="إعادة", emoji="🔄", style=discord.ButtonStyle.primary, row=0)
    async def b_restart(self, interaction, button):
        await self._power(interaction, "restart")

    @discord.ui.button(label="قتل", emoji="💀", style=discord.ButtonStyle.secondary, row=0)
    async def b_kill(self, interaction, button):
        await self._power(interaction, "kill")

    @discord.ui.button(label="تحديث", emoji="🔃", style=discord.ButtonStyle.secondary, row=0)
    async def b_refresh(self, interaction, button):
        await interaction.response.defer()
        await interaction.edit_original_response(embed=await panel_embed(self.server_id), view=self)

    @discord.ui.button(label="السجل", emoji="📜", style=discord.ButtonStyle.secondary, row=1)
    async def b_log(self, interaction, button):
        await interaction.response.defer(ephemeral=True)
        try:
            out = await tail_log(self.server_id)
        except FalixError as e:
            await interaction.followup.send(fmt_err(e), ephemeral=True)
            return
        await interaction.followup.send(f"```\n{out}\n```"[:1950], ephemeral=True)

    @discord.ui.button(label="اللاعبون", emoji="👥", style=discord.ButtonStyle.secondary, row=1)
    async def b_players(self, interaction, button):
        if is_freak(self.server_id):
            await deny(interaction, "⚠️ قائمة اللاعبين غير مدعومة على FreakHosting. استخدم الكونسول: list")
            return
        await interaction.response.defer(ephemeral=True)
        try:
            data = (await falix("GET", f"/servers/{self.server_id}/players/online")).get("data", [])
        except FalixError as e:
            await interaction.followup.send(fmt_err(e), ephemeral=True)
            return
        if isinstance(data, dict):
            data = data.get("players") or data.get("online") or []
        names = [str(p.get("name") or p.get("username") or p) if isinstance(p, dict) else str(p) for p in data]
        await interaction.followup.send(("👥 المتصلون: " + ", ".join(names)) if names else "لا يوجد لاعبون متصلون.", ephemeral=True)

    @discord.ui.button(label="كونسول", emoji="⌨️", style=discord.ButtonStyle.secondary, row=1)
    async def b_console(self, interaction, button):
        await interaction.response.send_modal(ConsoleModal(self.server_id))

    @discord.ui.button(label="إضافة", emoji="🧩", style=discord.ButtonStyle.secondary, row=1)
    async def b_plugin(self, interaction, button):
        await interaction.response.send_modal(AddonModal(self.server_id, "plugins"))

    @discord.ui.button(label="مود", emoji="📦", style=discord.ButtonStyle.secondary, row=1)
    async def b_mod(self, interaction, button):
        await interaction.response.send_modal(AddonModal(self.server_id, "mods"))

    @discord.ui.button(label="حذف السيرفر", emoji="🗑️", style=discord.ButtonStyle.danger, row=2)
    async def b_delete(self, interaction, button):
        await start_delete(interaction, self.server_id)


@bot.tree.command(name="panel", description="لوحة تحكم السيرفر بالأزرار")
@app_commands.describe(server="اختر السيرفر")
@app_commands.autocomplete(server=server_autocomplete)
async def panel_cmd(interaction: discord.Interaction, server: str):
    if not can_control(interaction.user.id, server):
        await deny(interaction)
        return
    await interaction.response.defer(ephemeral=True)
    await interaction.followup.send(embed=await panel_embed(server), view=PanelView(server), ephemeral=True)


@bot.tree.command(name="console", description="إرسال أمر لكونسول السيرفر")
@app_commands.describe(server="اختر السيرفر", command="الأمر بدون /")
@app_commands.autocomplete(server=server_autocomplete)
async def console_cmd(interaction: discord.Interaction, server: str, command: str):
    if not can_control(interaction.user.id, server):
        await deny(interaction)
        return
    await interaction.response.defer(ephemeral=True)
    command = command.strip().lstrip("/")
    try:
        await console(server, command)
        await asyncio.sleep(3)
        out = await tail_log(server, 12)
    except FalixError as e:
        await interaction.followup.send(fmt_err(e))
        return
    await interaction.followup.send(f"⌨️ `{command}`\n```\n{out}\n```"[:1950])


# ---------------------------------------------------------------------------
# Delete a server (irreversible): warning -> confirm button -> type the name
# ---------------------------------------------------------------------------
async def server_display_name(server_id) -> str:
    name = DATA["servers"].get(str(server_id), {}).get("name")
    if name:
        return name
    try:
        return (await falix("GET", f"/servers/{server_id}")).get("data", {}).get("name") or str(server_id)
    except FalixError:
        return str(server_id)


class DeleteModal(discord.ui.Modal):
    def __init__(self, server_id, name: str):
        super().__init__(title="تأكيد حذف السيرفر")
        self.server_id, self.name = server_id, name
        self.confirm = discord.ui.TextInput(label=f"اكتب اسم السيرفر للتأكيد: {name}"[:45], max_length=60)
        self.add_item(self.confirm)

    async def on_submit(self, interaction: discord.Interaction):
        if not can_control(interaction.user.id, self.server_id):
            await deny(interaction)
            return
        if self.confirm.value.strip() != self.name:
            await interaction.response.send_message("❎ الاسم غير مطابق. لم يُحذف شيء.", ephemeral=True)
            return
        await interaction.response.defer(ephemeral=True)
        try:
            await falix("DELETE", f"/servers/{self.server_id}", idem=True)
        except FalixError as e:
            await interaction.followup.send(fmt_err(e))
            return
        DATA["servers"].pop(str(self.server_id), None)
        save_data()
        await interaction.followup.send(f"🗑️ تم حذف السيرفر **{self.name}** نهائياً.")


class ConfirmDeleteView(OwnedView):
    def __init__(self, owner_id: int, server_id, name: str):
        super().__init__(owner_id)
        self.server_id, self.name = server_id, name

    @discord.ui.button(label="أفهم، تابع للحذف", emoji="⚠️", style=discord.ButtonStyle.danger)
    async def go(self, interaction: discord.Interaction, button: discord.ui.Button):
        await interaction.response.send_modal(DeleteModal(self.server_id, self.name))

    @discord.ui.button(label="إلغاء", style=discord.ButtonStyle.secondary)
    async def cancel(self, interaction: discord.Interaction, button: discord.ui.Button):
        await interaction.response.edit_message(content="تم الإلغاء.", view=None)


async def start_delete(interaction: discord.Interaction, server_id):
    if not can_control(interaction.user.id, server_id):
        await deny(interaction)
        return
    if is_freak(server_id):
        await deny(interaction, "⚠️ حذف السيرفرات عبر البوت غير مدعوم على FreakHosting (Falix فقط).")
        return
    name = await server_display_name(server_id)
    text = (
        f"⚠️ **حذف السيرفر `{name}` نهائي ولا يمكن التراجع عنه.**\n"
        "تُحذف ملفاته وعوالمه وإضافاته بالكامل. اضغط للمتابعة، وسأطلب منك كتابة اسم السيرفر."
    )
    view = ConfirmDeleteView(interaction.user.id, server_id, name)
    if interaction.response.is_done():
        await interaction.followup.send(text, view=view, ephemeral=True)
    else:
        await interaction.response.send_message(text, view=view, ephemeral=True)


@bot.tree.command(name="delete-server", description="حذف سيرفر نهائياً")
@app_commands.describe(server="اختر السيرفر")
@app_commands.autocomplete(server=server_autocomplete)
async def delete_server_cmd(interaction: discord.Interaction, server: str):
    await start_delete(interaction, server)


# ---------------------------------------------------------------------------
# /verify : one-tap access to Falix's human verification, then start the server
# (the verification itself must be completed by you in the browser)
# ---------------------------------------------------------------------------
class VerifyView(discord.ui.View):
    def __init__(self, server_id, url: str):
        super().__init__(timeout=900)
        self.server_id = server_id
        self.add_item(discord.ui.Button(label="افتح صفحة التحقق", emoji="🔐", url=url))

    @discord.ui.button(label="أنهيت التحقق، شغّل السيرفر", emoji="🟢", style=discord.ButtonStyle.success)
    async def retry(self, interaction: discord.Interaction, button: discord.ui.Button):
        await try_start(interaction, self.server_id, edit=True)


async def try_start(interaction: discord.Interaction, server_id, edit: bool = False):
    if not can_control(interaction.user.id, server_id):
        await deny(interaction)
        return
    if not interaction.response.is_done():
        await interaction.response.defer(ephemeral=True)
    send = (lambda **kw: interaction.edit_original_response(**kw)) if edit else (lambda **kw: interaction.followup.send(ephemeral=True, **kw))
    try:
        await srv_power(server_id, "start")
    except FalixError as e:
        if e.action_url:
            await send(
                content="🔐 يطلب Falix تحققاً سريعاً قبل التشغيل. افتح الصفحة وأكمله، ثم اضغط الزر الأخضر.",
                view=VerifyView(server_id, e.action_url),
            )
        else:
            await send(content=fmt_err(e), view=None)
        return
    await send(content="🟢 تم إرسال أمر التشغيل. استخدم /panel لمتابعة الحالة.", view=None)


@bot.tree.command(name="verify", description="تشغيل سيرفر مع رابط التحقق من Falix عند الحاجة")
@app_commands.describe(server="اختر السيرفر")
@app_commands.autocomplete(server=server_autocomplete)
async def verify_cmd(interaction: discord.Interaction, server: str):
    await try_start(interaction, server)


@bot.tree.command(name="autorestart", description="إعادة تشغيل السيرفر تلقائياً بعد كل تثبيت إضافة أو مود")
@app_commands.describe(server="اختر السيرفر", enabled="تفعيل أو إيقاف")
@app_commands.autocomplete(server=server_autocomplete)
async def autorestart_cmd(interaction: discord.Interaction, server: str, enabled: bool):
    if not can_control(interaction.user.id, server):
        await deny(interaction)
        return
    info = DATA["servers"].setdefault(str(server), {"owner": interaction.user.id})
    info["autorestart"] = enabled
    save_data()
    await interaction.response.send_message(
        "✅ سيُعاد تشغيل السيرفر بعد كل تثبيت." if enabled else "⏹️ لن يُعاد تشغيل السيرفر تلقائياً بعد التثبيت.", ephemeral=True
    )


# ---------------------------------------------------------------------------
# Keep-alive watchdog: restarts a stopped server (while this bot is running)
# ---------------------------------------------------------------------------
@bot.tree.command(name="keepalive", description="مراقبة السيرفر وإعادة تشغيله تلقائياً إذا توقف")
@app_commands.describe(server="اختر السيرفر", enabled="تفعيل أو إيقاف")
@app_commands.autocomplete(server=server_autocomplete)
async def keepalive_cmd(interaction: discord.Interaction, server: str, enabled: bool):
    if not can_control(interaction.user.id, server):
        await deny(interaction)
        return
    info = DATA["servers"].setdefault(str(server), {"owner": interaction.user.id})
    info["keepalive"] = enabled
    save_data()
    msg = "✅ فُعّلت المراقبة: يفحص البوت السيرفر كل دقيقتين ويشغّله إذا كان متوقفاً." if enabled else "⏹️ أُوقفت المراقبة."
    await interaction.response.send_message(msg, ephemeral=True)


async def watchdog():
    await bot.wait_until_ready()
    notified: dict = {}
    while not bot.is_closed():
        for sid, info in list(DATA["servers"].items()):
            if not info.get("keepalive"):
                continue
            try:
                st = (await srv_status(sid)).get("data", {})
                if st.get("state") == "offline" and not st.get("lifecycle_status"):
                    await srv_power(sid, "start")
                    print(f"[watchdog] started {sid}")
            except FalixError as e:
                if e.action_url and time.time() - notified.get(sid, 0) > 1800:
                    notified[sid] = time.time()
                    try:
                        user = await bot.fetch_user(info.get("owner", 0))
                        await user.send(
                            f"🔐 سيرفر **{info.get('name', sid)}** متوقف، وFalix يطلب تحققاً قبل تشغيله. "
                            f"أكمله من هنا وسيشغّله البوت بعدها:\n{e.action_url}"
                        )
                    except Exception:
                        pass
            except Exception as e:  # noqa: BLE001
                print(f"[watchdog] {sid}: {e}")
            await asyncio.sleep(1)
        await asyncio.sleep(120)


# ---------------------------------------------------------------------------
# Self-update: checks GitHub Releases, replaces the exe and restarts (settings are kept)
# ---------------------------------------------------------------------------
def vtuple(v: str) -> tuple:
    return tuple(int(x) for x in re.findall(r"\d+", v))[:4]


def can_self_update() -> bool:
    return (
        getattr(sys, "frozen", False) and os.name == "nt" and not VERSION.startswith("__")
        and os.getenv("AUTO_UPDATE", "1") != "0"
    )


async def check_update(apply: bool = True) -> bool:
    """Returns True if an update was applied (the process is replaced right after)."""
    if not can_self_update():
        return False
    headers = {"Accept": "application/vnd.github+json", "User-Agent": "FalixBot-updater"}
    async with aiohttp.ClientSession(headers=headers, timeout=aiohttp.ClientTimeout(total=180)) as session:
        async with session.get(f"https://api.github.com/repos/{GITHUB_REPO}/releases/latest") as r:
            if r.status != 200:
                return False
            rel = await r.json()
        tag = rel.get("tag_name", "")
        if not tag or vtuple(tag) <= vtuple(VERSION):
            return False
        asset = next((a for a in rel.get("assets", []) if a.get("name", "").lower() == "falixbot.exe"), None)
        if not asset:
            return False
        print(f"New version {tag} found (current {VERSION}). Downloading...")
        exe = Path(sys.executable)
        new_path = exe.with_name("FalixBot.update.exe")
        sha = hashlib.sha256()
        async with session.get(asset["browser_download_url"]) as dl:
            if dl.status != 200:
                return False
            with open(new_path, "wb") as f:
                async for chunk in dl.content.iter_chunked(1 << 20):
                    f.write(chunk)
                    sha.update(chunk)
    digest = (asset.get("digest") or "").replace("sha256:", "")
    with open(new_path, "rb") as f:
        head = f.read(2)
    if head != b"MZ" or new_path.stat().st_size < 1_000_000 or (digest and digest != sha.hexdigest()):
        print("Update download looks corrupted; skipped.")
        new_path.unlink(missing_ok=True)
        return False
    if not apply:
        return False
    old = exe.with_name("FalixBot.old.exe")
    try:
        old.unlink(missing_ok=True)
        os.replace(exe, old)  # a running exe can be renamed on Windows
        os.replace(new_path, exe)
    except OSError as e:
        print(f"Could not apply update: {e}")
        if not exe.exists() and old.exists():
            os.replace(old, exe)
        return False
    print(f"Updated to {tag}. Restarting...")
    env = {k: v for k, v in os.environ.items() if not k.startswith("_PYI")}
    env["PYINSTALLER_RESET_ENVIRONMENT"] = "1"
    subprocess.Popen([str(exe)], cwd=str(exe.parent), env=env, creationflags=0x00000010 | 0x00000200, close_fds=True)
    os._exit(0)


async def update_loop():
    await bot.wait_until_ready()
    while not bot.is_closed():
        await asyncio.sleep(1800)
        if CREATING:
            continue
        try:
            await check_update()
        except Exception as e:  # noqa: BLE001
            print(f"[update] {e}")


def cleanup_old_exe():
    try:
        if getattr(sys, "frozen", False):
            Path(sys.executable).with_name("FalixBot.old.exe").unlink(missing_ok=True)
            Path(sys.executable).with_name("FalixBot.update.exe").unlink(missing_ok=True)
    except OSError:
        pass


# ---------------------------------------------------------------------------
# ChatGPT
# ---------------------------------------------------------------------------
@bot.tree.command(name="ask", description="اسأل ChatGPT")
@app_commands.describe(prompt="سؤالك")
async def ask_cmd(interaction: discord.Interaction, prompt: str):
    if not is_admin(interaction.user.id):
        await deny(interaction, "⛔ هذا الأمر للمشرفين فقط.")
        return
    if not OPENAI_API_KEY:
        await interaction.response.send_message("⚠️ OPENAI_API_KEY غير مضبوط في ملف .env", ephemeral=True)
        return
    await interaction.response.defer()
    try:
        answer = await ask_openai(interaction.user.id, prompt)
    except Exception as e:
        await interaction.followup.send(f"❌ OpenAI: {e}"[:1900])
        return
    header = f"**{prompt[:150]}**\n"
    text = answer if len(answer) <= 1800 else answer[:1800] + "…"
    await interaction.followup.send(header + text)


@bot.tree.command(name="clear", description="مسح ذاكرة محادثتك مع ChatGPT")
async def clear_cmd(interaction: discord.Interaction):
    HISTORY.pop(interaction.user.id, None)
    await interaction.response.send_message("🧹 تم مسح المحادثة.", ephemeral=True)


@bot.event
async def on_ready():
    print(f"Logged in as {bot.user} — bot is running. (version {VERSION})")


if __name__ == "__main__":
    cleanup_old_exe()
    try:
        asyncio.run(check_update())  # update before logging in; restarts itself if a new version exists
    except Exception as e:  # noqa: BLE001
        print(f"[update] skipped: {e}")
    bot.run(DISCORD_TOKEN)
