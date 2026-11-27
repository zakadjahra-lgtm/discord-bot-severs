"""
FalixNodes Discord Bot
Control your FalixNodes servers (start / stop / restart / kill / status) from Discord
and chat with ChatGPT (/ask).

Secrets are read from environment variables or a .env file next to the program:
    DISCORD_TOKEN       - your Discord bot token
    FALIX_API_KEY       - your FalixNodes API key (flx_live_...)
    ALLOWED_USER_IDS    - comma separated Discord user IDs allowed to use the bot
    OPENAI_API_KEY      - (optional) OpenAI key for /ask; OPENAI_MODEL defaults to gpt-4o-mini
    AUTOSTART           - (optional) set to 0 to disable start-with-Windows
"""

import os
import sys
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

ENV_NAMES = [".env", ".env.txt", "env.txt", "env", "config.env"]


def find_env_file():
    for folder in (BASE_DIR, Path.cwd()):
        for name in ENV_NAMES:
            f = folder / name
            if f.is_file():
                return f
    return None


env_file = find_env_file()
if env_file:
    load_dotenv(env_file, encoding="utf-8-sig")  # utf-8-sig handles Notepad's BOM
    print(f"Loaded settings from: {env_file}")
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
        (BASE_DIR / ".env").write_text(lines, encoding="utf-8")
        print(f"Saved to {BASE_DIR / '.env'}")
    except OSError as e:
        print(f"Could not save .env ({e}); using values for this run only.")
    os.environ["DISCORD_TOKEN"], os.environ["FALIX_API_KEY"], os.environ["ALLOWED_USER_IDS"] = token, key, uid

DISCORD_TOKEN = os.getenv("DISCORD_TOKEN", "").strip()
FALIX_API_KEY = os.getenv("FALIX_API_KEY", "").strip()
ALLOWED_USER_IDS = {
    int(x) for x in os.getenv("ALLOWED_USER_IDS", "").replace(" ", "").split(",") if x.isdigit()
}
API_BASE = "https://client.falixnodes.net/api/v2"
OPENAI_API_KEY = os.getenv("OPENAI_API_KEY", "").strip()
OPENAI_MODEL = os.getenv("OPENAI_MODEL", "gpt-4o-mini").strip()
AI_SYSTEM_PROMPT = os.getenv(
    "AI_SYSTEM_PROMPT", "You are a helpful assistant inside a Discord bot. Reply in the user's language, concisely."
)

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
    pass


async def falix(method: str, path: str, **kwargs):
    headers = {"Authorization": f"Bearer {FALIX_API_KEY}"}
    async with aiohttp.ClientSession(headers=headers) as session:
        async with session.request(method, f"{API_BASE}{path}", **kwargs) as resp:
            try:
                body = await resp.json(content_type=None)
            except Exception:
                body = {}
            if resp.status >= 400:
                err = (body or {}).get("error", {}) if isinstance(body, dict) else {}
                msg = err.get("message") or f"HTTP {resp.status}"
                extra = ""
                if err.get("action_url"):
                    extra = f"\nافتح هذا الرابط للتحقق ثم أعد المحاولة خلال 5 دقائق:\n{err['action_url']}"
                raise FalixError(f"{err.get('code', 'error')}: {msg}{extra}")
            return body


def server_id_of(s: dict):
    return s.get("id") or s.get("server_id")


async def list_servers():
    body = await falix("GET", "/servers", params={"limit": 100})
    return body.get("data", [])


# ---------------------------------------------------------------------------
# Bot
# ---------------------------------------------------------------------------
class Bot(discord.Client):
    def __init__(self):
        super().__init__(intents=discord.Intents.default())
        self.tree = app_commands.CommandTree(self)

    async def setup_hook(self):
        await self.tree.sync()


bot = Bot()


def allowed(interaction: discord.Interaction) -> bool:
    return interaction.user.id in ALLOWED_USER_IDS


async def server_autocomplete(interaction: discord.Interaction, current: str):
    if not allowed(interaction):
        return []
    try:
        servers = await list_servers()
    except Exception:
        return []
    out = []
    for s in servers:
        name = s.get("name") or str(server_id_of(s))
        if current.lower() in name.lower():
            out.append(app_commands.Choice(name=name[:100], value=str(server_id_of(s))))
    return out[:25]


async def guard(interaction: discord.Interaction) -> bool:
    if not allowed(interaction):
        await interaction.response.send_message("⛔ ليس لديك صلاحية استخدام هذا البوت.", ephemeral=True)
        return False
    return True


@bot.tree.command(name="servers", description="عرض سيرفراتك في FalixNodes")
async def servers_cmd(interaction: discord.Interaction):
    if not await guard(interaction):
        return
    await interaction.response.defer(ephemeral=True)
    try:
        servers = await list_servers()
    except FalixError as e:
        await interaction.followup.send(f"❌ {e}")
        return
    if not servers:
        await interaction.followup.send("لا توجد سيرفرات.")
        return
    lines = [f"• **{s.get('name', '?')}** — `{server_id_of(s)}`" for s in servers]
    await interaction.followup.send("\n".join(lines)[:1900])


async def power(interaction: discord.Interaction, server: str, signal: str, emoji: str):
    if not await guard(interaction):
        return
    await interaction.response.defer(ephemeral=True)
    try:
        await falix("POST", f"/servers/{server}/power", json={"signal": signal})
    except FalixError as e:
        await interaction.followup.send(f"❌ {e}")
        return
    await interaction.followup.send(f"{emoji} تم إرسال أمر **{signal}** للسيرفر `{server}`.")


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
    if not await guard(interaction):
        return
    await interaction.response.defer(ephemeral=True)
    try:
        body = await falix("GET", f"/servers/{server}/status")
    except FalixError as e:
        await interaction.followup.send(f"❌ {e}")
        return
    data = body.get("data", {})
    state = data.get("state", "unknown")
    await interaction.followup.send(f"📊 حالة السيرفر `{server}`: **{state}**")


@bot.tree.command(name="ask", description="اسأل ChatGPT")
@app_commands.describe(prompt="سؤالك")
async def ask_cmd(interaction: discord.Interaction, prompt: str):
    if not await guard(interaction):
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
    if not await guard(interaction):
        return
    HISTORY.pop(interaction.user.id, None)
    await interaction.response.send_message("🧹 تم مسح المحادثة.", ephemeral=True)


@bot.event
async def on_ready():
    print(f"Logged in as {bot.user} — bot is running.")


if __name__ == "__main__":
    bot.run(DISCORD_TOKEN)
