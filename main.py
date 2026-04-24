import discord
import yt_dlp
import asyncio
import re
import os # Import os เพื่อดึงค่าจากระบบ
import aiohttp
from aiohttp import web
from discord.ui import View, Button

# --- ตั้งค่า Config (ใช้ Environment Variable) ---
TOKEN = os.getenv('DISCORD_TOKEN') # ดึง Token จาก Settings ของ Render
MUSIC_CHANNEL_ID = int(os.getenv('MUSIC_CHANNEL_ID', 1495811287794319561))
DEFAULT_VOICE_CHANNEL_ID = int(os.getenv('DEFAULT_VOICE_CHANNEL_ID', 0))
PORT = int(os.getenv('PORT', 5000)) # Render จะส่ง PORT มาให้อัตโนมัติ
# ---------------------

intents = discord.Intents.default()
intents.message_content = True
client = discord.Client(intents=intents)

queues = {}
control_messages = {}

# --- FFmpeg & YTDL Setup ---
# ใน Render (Linux) ต้องใช้ path แบบนี้
ffmpeg_options = {
    'before_options': '-reconnect 1 -reconnect_streamed 1 -reconnect_delay_max 5',
    'options': '-vn'
}

ytdl_full_options = {
    'format': 'bestaudio/best',
    'outtmpl': '%(extractor)s-%(id)s-%(title)s.%(ext)s',
    'restrictfilenames': True,
    'noplaylist': False,
    'nocheckcertificate': True,
    'ignoreerrors': True,
    'logtostderr': False,
    'quiet': True,
    'no_warnings': True,
    'default_search': 'auto',
    'source_address': '0.0.0.0'
}

ytdl_fast_options = {
    'quiet': True,
    'no_warnings': True,
    'extract_flat': 'in_playlist',
    'skip_download': True,
    'noplaylist': False
}

ytdl_full = yt_dlp.YoutubeDL(ytdl_full_options)
ytdl_fast = yt_dlp.YoutubeDL(ytdl_fast_options)

class YTDLSource(discord.PCMVolumeTransformer):
    def __init__(self, source, *, data, volume=0.5):
        super().__init__(source, volume)
        self.data = data
        self.title = data.get('title')
        self.url = data.get('url')

    @classmethod
    async def from_url(cls, url, *, loop=None, stream=False):
        loop = loop or asyncio.get_event_loop()
        data = await loop.run_in_executor(None, lambda: ytdl_full.extract_info(url, download=not stream))
        
        if 'entries' in data:
            data = data['entries'][0]
            
        filename = data['url'] if stream else ytdl_full.prepare_filename(data)
        return cls(discord.FFmpegPCMAudio(filename, **ffmpeg_options), data=data)

async def get_spotify_title(url):
    try:
        conn = aiohttp.TCPConnector(ssl=False)
        async with aiohttp.ClientSession(connector=conn) as session:
            async with session.get(url) as response:
                if response.status == 200:
                    html = await response.text()
                    title_match = re.search(r'<title>(.*?)</title>', html)
                    if title_match:
                        raw_title = title_match.group(1)
                        clean_title = raw_title.replace(' - Spotify', '').replace(' | Spotify', '').strip()
                        return clean_title
    except Exception as e:
        print(f"Spotify Scraping Error: {e}")
    return None

async def get_lazy_entries(url):
    loop = asyncio.get_event_loop()
    entries = []
    
    try:
        if 'spotify.com' in url:
            title = await get_spotify_title(url)
            if title:
                entries.append({'url': url, 'title': title, 'is_spotify': True})
            return entries
        else:
            data = await loop.run_in_executor(None, lambda: ytdl_fast.extract_info(url, download=False))
            if 'entries' in data:
                for entry in data['entries']:
                    if entry:
                        video_url = entry.get('url')
                        if not video_url and entry.get('id'): video_url = f"https://www.youtube.com/watch?v={entry['id']}"
                        entries.append({'url': video_url, 'title': entry.get('title', 'Unknown Title'), 'is_spotify': False})
            else:
                entries.append({'url': url, 'title': data.get('title', 'Unknown Title'), 'is_spotify': False})
            return entries
    except Exception as e:
        print(f"Extract error: {e}")
        return []

def get_queue_string(guild_id):
    if guild_id not in queues or not queues[guild_id]: return ""
    q_list = queues[guild_id]
    msg = "\n\n📜 **รายการคิวถัดไป:**"
    for i, item in enumerate(q_list[:5], start=1):
        title = item.get('title') if isinstance(item, dict) else getattr(item, 'title', 'Unknown')
        msg += f"\n{i}. {title}"
    if len(q_list) > 5: msg += f"\n...และอีก **{len(q_list) - 5}** เพลง"
    return msg

async def update_control_panel_display(guild_id, channel):
    if guild_id not in control_messages: return
    try:
        msg = await channel.fetch_message(control_messages[guild_id])
        vc = client.get_guild(guild_id).voice_client
        current_title = "ไม่ทราบชื่อเพลง"
        if vc and vc.source: current_title = vc.source.title
        content = f'🎶 **กำลังเล่น:** {current_title}{get_queue_string(guild_id)}'
        await msg.edit(content=content)
    except Exception as e: print(f"Error updating queue display: {e}")

class MusicControls(View):
    def __init__(self):
        super().__init__(timeout=None)
    
    @discord.ui.button(label="⏸️ Pause", style=discord.ButtonStyle.primary)
    async def pause_button(self, interaction: discord.Interaction, button: discord.ui.Button):
        vc = interaction.guild.voice_client
        if not vc: return
        if vc.is_playing():
            vc.pause()
            button.label = "▶️ Resume"
            await interaction.response.edit_message(view=self)
        elif vc.is_paused():
            vc.resume()
            button.label = "⏸️ Pause"
            await interaction.response.edit_message(view=self)

    @discord.ui.button(label="⏭️ Skip", style=discord.ButtonStyle.secondary)
    async def skip_button(self, interaction: discord.Interaction, button: discord.ui.Button):
        vc = interaction.guild.voice_client
        if vc and (vc.is_playing() or vc.is_paused()):
            vc.stop()
            await interaction.response.send_message("⏭️ ข้ามเพลงแล้วครับ", delete_after=3)

    @discord.ui.button(label="⏹️ Stop", style=discord.ButtonStyle.danger)
    async def stop_button(self, interaction: discord.Interaction, button: discord.ui.Button):
        vc = interaction.guild.voice_client
        guild_id = interaction.guild.id
        if vc:
            if guild_id in queues: queues[guild_id] = []
            if guild_id in control_messages:
                try:
                    msg = await interaction.channel.fetch_message(control_messages[guild_id])
                    await msg.delete()
                except: pass
                del control_messages[guild_id]
            vc.stop()
            await vc.disconnect()
            await interaction.response.send_message("⏹️ หยุดเพลงแล้วครับ", delete_after=5)

async def play_music(guild_id, channel, voice_channel, source):
    def after_play(e):
        if e: print(f'Player error: {e}')
        asyncio.run_coroutine_threadsafe(check_queue(guild_id, channel, voice_channel), client.loop)
    voice_channel.play(source, after=after_play)
    try:
        content = f'🎶 **กำลังเล่น:** {source.title}{get_queue_string(guild_id)}'
        if guild_id in control_messages:
            try:
                old_msg = await channel.fetch_message(control_messages[guild_id])
                await old_msg.delete()
            except: pass
        new_msg = await channel.send(content, view=MusicControls())
        control_messages[guild_id] = new_msg.id
    except Exception as e: print(f"Error updating control panel: {e}")

async def check_queue(guild_id, channel, voice_channel):
    if guild_id in queues and queues[guild_id]:
        next_item = queues[guild_id].pop(0)
        try:
            if isinstance(next_item, dict):
                if next_item.get('is_spotify'):
                    search_url = f"ytsearch:{next_item['title']}"
                    source = await YTDLSource.from_url(search_url, loop=client.loop, stream=True)
                    source.title = next_item['title']
                else:
                    source = await YTDLSource.from_url(next_item['url'], loop=client.loop, stream=True)
                await play_music(guild_id, channel, voice_channel, source)
            else:
                await play_music(guild_id, channel, voice_channel, next_item)
        except Exception as e:
            print(f"Error loading deferred song: {e}")
            title = next_item.get('title', 'Unknown') if isinstance(next_item, dict) else 'Unknown'
            await channel.send(f"⚠️ โหลดเพลง **{title}** ไม่สำเร็จ ข้าม...", delete_after=5)
            await check_queue(guild_id, channel, voice_channel)

async def process_song_request(url):
    if not client.is_ready(): return {"status": "error", "message": "Bot is not ready yet."}
    target_guild = None
    target_voice_channel = None
    target_text_channel = None
    if client.voice_clients:
        vc = client.voice_clients[0]
        target_guild = vc.guild
        target_voice_channel = vc.channel
        target_text_channel = client.get_channel(MUSIC_CHANNEL_ID)
    if not target_guild and DEFAULT_VOICE_CHANNEL_ID != 0:
        target_voice_channel = client.get_channel(DEFAULT_VOICE_CHANNEL_ID)
        if target_voice_channel:
            target_guild = target_voice_channel.guild
            target_text_channel = client.get_channel(MUSIC_CHANNEL_ID)
    if not target_guild or not target_text_channel: return {"status": "error", "message": "Cannot find guild or text channel."}
    guild_id = target_guild.id
    try:
        lazy_entries = await get_lazy_entries(url)
        if not lazy_entries: return {"status": "error", "message": "No songs found."}
        if not client.voice_clients or client.voice_clients[0].channel != target_voice_channel:
             if not client.voice_clients: voice_channel = await target_voice_channel.connect()
             else: voice_channel = client.voice_clients[0]
        else: voice_channel = client.voice_clients[0]
        if voice_channel.is_playing() or voice_channel.is_paused():
            if guild_id not in queues: queues[guild_id] = []
            queues[guild_id].extend(lazy_entries)
            msg = f"🌐 **(Extension) เพิ่ม {len(lazy_entries)} เพลงในคิวแล้ว**"
            if len(lazy_entries) == 1: msg = f"🌐 **(Extension) เพิ่มในคิวแล้ว:** {lazy_entries[0]['title']}"
            await target_text_channel.send(msg, delete_after=10)
            await update_control_panel_display(guild_id, target_text_channel)
        else:
            first_song = lazy_entries.pop(0)
            if lazy_entries:
                if guild_id not in queues: queues[guild_id] = []
                queues[guild_id].extend(lazy_entries)
            if first_song.get('is_spotify'):
                 search_url = f"ytsearch:{first_song['title']}"
                 source = await YTDLSource.from_url(search_url, loop=client.loop, stream=True)
                 source.title = first_song['title']
            else: source = await YTDLSource.from_url(first_song['url'], loop=client.loop, stream=True)
            await play_music(guild_id, target_text_channel, voice_channel, source)
        return {"status": "success", "title": f"{len(lazy_entries)} songs" if len(lazy_entries) > 0 else source.title}
    except Exception as e:
        print(f"Extension Error: {e}")
        return {"status": "error", "message": str(e)}

async def handle_add_song(request):
    data = await request.json()
    url = data.get('url')
    if not url: return web.json_response({"status": "error", "message": "No URL provided"}, status=400)
    result = await process_song_request(url)
    response = web.json_response(result)
    response.headers['Access-Control-Allow-Origin'] = '*'
    return response

@client.event
async def on_ready():
    print(f'✅ Logged in as {client.user}')
    print(f'🌐 API Server running on port {PORT}')

@client.event
async def on_voice_state_update(member, before, after):
    if member.id == client.user.id:
        if before.channel and after.channel is None:
            guild_id = before.channel.guild.id
            if guild_id in queues: queues[guild_id] = []
            if guild_id in control_messages:
                try:
                    channel = client.get_channel(MUSIC_CHANNEL_ID)
                    if channel:
                        msg = await channel.fetch_message(control_messages[guild_id])
                        await msg.delete()
                except: pass
                del control_messages[guild_id]

@client.event
async def on_message(message):
    if message.author.bot: return
    if message.channel.id != MUSIC_CHANNEL_ID: return
    if not message.content.startswith('http'): return
    try: await message.delete()
    except: pass
    if message.author.voice is None:
        await message.channel.send("❌ เข้าห้องเสียงก่อนนะครับ", delete_after=5)
        return
    channel = message.author.voice.channel
    guild_id = message.guild.id
    if not client.voice_clients: voice_channel = await channel.connect()
    else:
        voice_channel = client.voice_clients[0]
        if voice_channel.channel != channel: await voice_channel.move_to(channel)
    try:
        async with message.channel.typing():
            lazy_entries = await get_lazy_entries(message.content)
            if not lazy_entries:
                await message.channel.send("❌ ไม่พบเพลงจากลิงค์นี้ครับ", delete_after=5)
                return
            if voice_channel.is_playing() or voice_channel.is_paused():
                if guild_id not in queues: queues[guild_id] = []
                queues[guild_id].extend(lazy_entries)
                msg = f"📝 **เพิ่ม {len(lazy_entries)} เพลงในคิวแล้ว**"
                if len(lazy_entries) == 1: msg = f"📝 **เพิ่มในคิวแล้ว:** {lazy_entries[0]['title']}"
                await message.channel.send(msg, delete_after=5)
                await update_control_panel_display(guild_id, message.channel)
            else:
                first_song = lazy_entries.pop(0)
                if lazy_entries:
                    if guild_id not in queues: queues[guild_id] = []
                    queues[guild_id].extend(lazy_entries)
                if first_song.get('is_spotify'):
                     search_url = f"ytsearch:{first_song['title']}"
                     source = await YTDLSource.from_url(search_url, loop=client.loop, stream=True)
                     source.title = first_song['title']
                else: source = await YTDLSource.from_url(first_song['url'], loop=client.loop, stream=True)
                await play_music(guild_id, message.channel, voice_channel, source)
    except Exception as e:
        print(f"Error: {e}")
        await message.channel.send("❌ โหลดเพลงไม่สำเร็จครับ", delete_after=5)

async def main():
    app = web.Application()
    app.add_routes([web.post('/add', handle_add_song)])
    runner = web.AppRunner(app)
    await runner.setup()
    # --- สำคัญ: ต้อง Listen ที่ 0.0.0.0 เพื่อให้ Render มองเห็น ---
    site = web.TCPSite(runner, '0.0.0.0', PORT)
    await asyncio.gather(client.start(TOKEN), site.start())

try:
    asyncio.run(main())
except KeyboardInterrupt:
    print("Stopping...")