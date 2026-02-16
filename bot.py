# bot2.py
# discord.py 2.x
# pip install -U discord.py

import os
import re
import asyncio
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

import discord
from discord.ext import commands, tasks

# =========================
# CONFIG
# =========================
TOKEN = os.getenv("TOKEN", "")

# روم العقوبة الوحيد الظاهر للميوت
PUNISH_CHANNEL_ID = 1472845204666056774

# روم إنشاء الصوت المؤقت
CREATE_VOICE_CHANNEL_ID = 1442900051243307170

# لون الإمبد (إذا احتجناه)
EMBED_COLOR = 0xF1C95E

# ايموجيات الردود
EMOJI_OK = str(discord.PartialEmoji(name="e", id=1458212400678440992))
EMOJI_BACK = str(discord.PartialEmoji(name="e", id=1458216812755030261))

# كلمات محظورة
# (نطبعها lowercase ونقارن على نص lowercase)
BANNED_WORDS = [
    "كس امك",
    "قحبة",
    "فقحتك",
    "حمار",
    "حيوان",
    "كس ابوك",
    "نيك",
    "نيقا",
    "يخرب بيتك",
    "زب",
    "زق",
    "بول",
    "سمبول",
    "يلعنك",
    "fuck",
    "fuck you",
    "كلب",
]

# ردود تلقائية في كل الرومات (مطابقة كاملة للرسالة)
AUTO_REPLIES = [
    ({"brb", "برب"}, f"تروح وترجع بالسلامة، موفق/ه {EMOJI_OK}"),
    ({"السلام عليكم", "السلام عليكم ورحمة الله وبركاته", "سلام"}, f"وعليكم السلام ورحمة الله وبركاته {EMOJI_OK}"),
    ({"باك", "back"}, f"ولكم باك {EMOJI_BACK}"),
]

# =========================
# BOT SETUP
# =========================
intents = discord.Intents.default()
intents.members = True
intents.message_content = True
intents.voice_states = True

bot = commands.Bot(command_prefix="!", intents=intents)

# =========================
# STATE (in-memory)
# =========================
@dataclass
class TempRoom:
    voice_id: int
    text_id: int
    owner_id: int

# user_id -> warnings count (قبل الميوت)
warn_count: dict[int, int] = {}

# user_id -> unmute datetime (UTC aware)
muted_until: dict[int, datetime] = {}

# user_id -> True إذا سبق وأخذ ميوت وانفك
had_mute_before: set[int] = set()

# temp voice channel id -> TempRoom
temp_rooms: dict[int, TempRoom] = {}

# =========================
# HELPERS
# =========================
def utcnow() -> datetime:
    return datetime.now(timezone.utc)

def normalize_text(s: str) -> str:
    # lowercase + strip + collapse spaces
    s = s.lower().strip()
    s = re.sub(r"\s+", " ", s)
    return s

def contains_banned_word(content: str) -> bool:
    text = normalize_text(content)
    return any(w in text for w in BANNED_WORDS)

async def safe_dm(user: discord.abc.User, text: str):
    try:
        await user.send(text)
    except discord.Forbidden:
        pass

async def safe_delete(msg: discord.Message):
    try:
        await msg.delete()
    except discord.Forbidden:
        pass
    except discord.NotFound:
        pass

async def ensure_muted_role(guild: discord.Guild) -> discord.Role:
    role = discord.utils.get(guild.roles, name="Muted")
    if role:
        return role

    role = await guild.create_role(name="Muted", reason="Auto-created muted role")
    return role

async def apply_muted_permissions_everywhere(guild: discord.Guild, muted_role: discord.Role):
    """
    المطلوب: الميوت ما يشوف إلا روم العقوبة فقط.
    نخلي:
      - كل الرومات: view_channel = False
      - روم العقوبة: view_channel = True + send_messages = True
    """
    punish = guild.get_channel(PUNISH_CHANNEL_ID)

    # اولًا: اضبط على الكاتيجوري/القنوات
    for ch in guild.channels:
        try:
            if punish and ch.id == punish.id:
                await ch.set_permissions(
                    muted_role,
                    view_channel=True,
                    send_messages=True,
                    read_message_history=True,
                    connect=False,
                    speak=False,
                )
            else:
                await ch.set_permissions(
                    muted_role,
                    view_channel=False,
                    send_messages=False,
                    read_message_history=False,
                    connect=False,
                    speak=False,
                )
        except discord.Forbidden:
            continue

async def mute_member_24h(member: discord.Member):
    guild = member.guild
    muted_role = await ensure_muted_role(guild)
    await apply_muted_permissions_everywhere(guild, muted_role)

    # أعطِ الرتبة
    try:
        await member.add_roles(muted_role, reason="Auto mute (3 violations)")
    except discord.Forbidden:
        return

    # مدة يوم
    muted_until[member.id] = utcnow() + timedelta(hours=24)

    # رسالة في روم العقوبة (مع منشن الرتبة)
    punish = guild.get_channel(PUNISH_CHANNEL_ID)
    if punish:
        await punish.send(f"{muted_role.mention}\n**أنت مبند بسبب خرقك للقوانين**")

async def unmute_member_if_needed(guild: discord.Guild, member_id: int):
    member = guild.get_member(member_id)
    if not member:
        return
    role = discord.utils.get(guild.roles, name="Muted")
    if role and role in member.roles:
        try:
            await member.remove_roles(role, reason="Mute expired")
        except discord.Forbidden:
            pass

async def ban_member_second_time(member: discord.Member):
    await safe_dm(member, "لقد تم تبنيدك بسبب خرق القوانين للمره الثانية")
    try:
        await member.ban(reason="Second offense after mute")
    except discord.Forbidden:
        pass

# =========================
# MUTE WATCHER
# =========================
@tasks.loop(seconds=30)
async def mute_watcher():
    now = utcnow()
    expired = [uid for uid, until in muted_until.items() if now >= until]
    if not expired:
        return

    for uid in expired:
        for g in bot.guilds:
            await unmute_member_if_needed(g, uid)

        muted_until.pop(uid, None)
        warn_count.pop(uid, None)
        had_mute_before.add(uid)  # بعد ما ينفك الميوت، أي مخالفة بعدها = باند

# =========================
# TEMP VOICE + DASHBOARD
# =========================
async def create_temp_room(member: discord.Member, create_channel: discord.VoiceChannel) -> TempRoom | None:
    guild = member.guild
    category = create_channel.category

    # صلاحيات الروم المؤقت
    overwrites_voice = {
        guild.default_role: discord.PermissionOverwrite(view_channel=True, connect=True),
        member: discord.PermissionOverwrite(
            view_channel=True, connect=True, speak=True,
            manage_channels=True, move_members=True
        ),
    }

    voice = await guild.create_voice_channel(
        name=f"Room | {member.display_name}",
        category=category,
        overwrites=overwrites_voice,
        reason="Temp voice created",
    )

    # قناة نصية للتحكم (عشان الداشبورد يكون واضح ويشتغل دائمًا)
    overwrites_text = {
        guild.default_role: discord.PermissionOverwrite(view_channel=False),
        member: discord.PermissionOverwrite(view_channel=True, send_messages=True, read_message_history=True),
    }
    # خلي الإدارة تشوفها لو تبغى لاحقًا (اختياري)
    text = await guild.create_text_channel(
        name=f"room-control-{member.display_name}".lower().replace(" ", "-"),
        category=category,
        overwrites=overwrites_text,
        reason="Temp control channel",
    )

    # نقل العضو للروم
    try:
        await member.move_to(voice, reason="Move to temp room")
    except discord.Forbidden:
        pass

    tr = TempRoom(voice_id=voice.id, text_id=text.id, owner_id=member.id)
    temp_rooms[voice.id] = tr
    return tr

async def delete_temp_room(guild: discord.Guild, voice_id: int):
    tr = temp_rooms.get(voice_id)
    if not tr:
        return

    vch = guild.get_channel(tr.voice_id)
    tch = guild.get_channel(tr.text_id)

    if vch:
        try:
            await vch.delete(reason="Temp room empty/deleted")
        except discord.Forbidden:
            pass
    if tch:
        try:
            await tch.delete(reason="Temp control deleted")
        except discord.Forbidden:
            pass

    temp_rooms.pop(voice_id, None)

def is_owner(voice_id: int, user_id: int) -> bool:
    tr = temp_rooms.get(voice_id)
    return bool(tr and tr.owner_id == user_id)

async def post_dashboard(guild: discord.Guild, tr: TempRoom):
    tch = guild.get_channel(tr.text_id)
    if not isinstance(tch, discord.TextChannel):
        return

    embed = discord.Embed(
        title="🎛️ داشبورد الروم المؤقت",
        description="استخدم الأزرار للتحكم بالروم الصوتي.",
        color=EMBED_COLOR
    )
    await tch.send(embed=embed, view=VoiceDashboardView(tr.voice_id))

# =========================
# DASHBOARD VIEW (نفس ترتيب الصورة)
# =========================
class VoiceDashboardView(discord.ui.View):
    def __init__(self, voice_id: int):
        super().__init__(timeout=None)
        self.voice_id = voice_id

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if not interaction.guild:
            return False
        if not is_owner(self.voice_id, interaction.user.id):
            await interaction.response.send_message("هذا الداشبورد خاص بصاحب الروم.", ephemeral=True)
            return False
        return True

    def _voice(self, guild: discord.Guild) -> discord.VoiceChannel | None:
        ch = guild.get_channel(self.voice_id)
        return ch if isinstance(ch, discord.VoiceChannel) else None

    # ===== الصف الأول =====
    @discord.ui.button(label="تغيير اسم", style=discord.ButtonStyle.secondary, row=0)
    async def rename_btn(self, interaction: discord.Interaction, button: discord.ui.Button):
        await interaction.response.send_modal(RenameModal(self.voice_id))

    @discord.ui.button(label="عدد الأعضاء", style=discord.ButtonStyle.secondary, row=0)
    async def limit_btn(self, interaction: discord.Interaction, button: discord.ui.Button):
        await interaction.response.send_modal(LimitModal(self.voice_id))

    @discord.ui.button(label="الخصوصية", style=discord.ButtonStyle.secondary, row=0)
    async def privacy_btn(self, interaction: discord.Interaction, button: discord.ui.Button):
        vch = self._voice(interaction.guild)
        if not vch:
            return await interaction.response.send_message("الروم غير موجود.", ephemeral=True)

        base = interaction.guild.default_role
        ow = vch.overwrites_for(base)

        # Toggle connect
        new_connect = not (ow.connect if ow.connect is not None else True)
        ow.connect = new_connect
        try:
            await vch.set_permissions(base, overwrite=ow)
            await interaction.response.send_message("✅ تم تغيير خصوصية القناة.", ephemeral=True)
        except discord.Forbidden:
            await interaction.response.send_message("❌ ما عندي صلاحية.", ephemeral=True)

    @discord.ui.button(label="الثقة", style=discord.ButtonStyle.success, row=0)
    async def trust_btn(self, interaction: discord.Interaction, button: discord.ui.Button):
        await interaction.response.send_modal(MemberPermModal(self.voice_id, mode="trust"))

    @discord.ui.button(label="عدم الثقة", style=discord.ButtonStyle.danger, row=0)
    async def untrust_btn(self, interaction: discord.Interaction, button: discord.ui.Button):
        await interaction.response.send_modal(MemberPermModal(self.voice_id, mode="untrust"))

    # ===== الصف الثاني =====
    @discord.ui.button(label="دعوة", style=discord.ButtonStyle.secondary, row=1)
    async def invite_btn(self, interaction: discord.Interaction, button: discord.ui.Button):
        vch = self._voice(interaction.guild)
        if not vch:
            return await interaction.response.send_message("الروم غير موجود.", ephemeral=True)
        try:
            inv = await vch.create_invite(max_uses=1, unique=True)
            await interaction.response.send_message(f"📩 رابط الدعوة: {inv.url}", ephemeral=True)
        except discord.Forbidden:
            await interaction.response.send_message("❌ ما عندي صلاحية.", ephemeral=True)

    @discord.ui.button(label="طرد", style=discord.ButtonStyle.secondary, row=1)
    async def kick_btn(self, interaction: discord.Interaction, button: discord.ui.Button):
        await interaction.response.send_modal(KickFromVoiceModal(self.voice_id))

    @discord.ui.button(label="تغيير منطقة", style=discord.ButtonStyle.secondary, row=1)
    async def region_btn(self, interaction: discord.Interaction, button: discord.ui.Button):
        await interaction.response.send_modal(RegionModal(self.voice_id))

    @discord.ui.button(label="حظر", style=discord.ButtonStyle.danger, row=1)
    async def ban_btn(self, interaction: discord.Interaction, button: discord.ui.Button):
        await interaction.response.send_modal(MemberPermModal(self.voice_id, mode="ban"))

    @discord.ui.button(label="رفع الحظر", style=discord.ButtonStyle.success, row=1)
    async def unban_btn(self, interaction: discord.Interaction, button: discord.ui.Button):
        await interaction.response.send_modal(MemberPermModal(self.voice_id, mode="unban"))

    # ===== الصف الثالث =====
    @discord.ui.button(label="أخذ الملكية", style=discord.ButtonStyle.secondary, row=2)
    async def take_owner_btn(self, interaction: discord.Interaction, button: discord.ui.Button):
        tr = temp_rooms.get(self.voice_id)
        if tr:
            tr.owner_id = interaction.user.id
        await interaction.response.send_message("👑 أنت الآن صاحب الروم.", ephemeral=True)

    @discord.ui.button(label="نقل ملكية", style=discord.ButtonStyle.secondary, row=2)
    async def transfer_btn(self, interaction: discord.Interaction, button: discord.ui.Button):
        await interaction.response.send_modal(TransferOwnerModal(self.voice_id))

    @discord.ui.button(label="إلغاء", style=discord.ButtonStyle.danger, row=2)
    async def delete_btn(self, interaction: discord.Interaction, button: discord.ui.Button):
        await interaction.response.send_message("🗑️ تم حذف الروم.", ephemeral=True)
        await delete_temp_room(interaction.guild, self.voice_id)

# =========================
# MODALS (Dashboard)
# =========================
class RenameModal(discord.ui.Modal, title="تغيير اسم الروم"):
    new_name = discord.ui.TextInput(label="الاسم الجديد", max_length=100)

    def __init__(self, voice_id: int):
        super().__init__()
        self.voice_id = voice_id

    async def on_submit(self, interaction: discord.Interaction):
        vch = interaction.guild.get_channel(self.voice_id)
        if not isinstance(vch, discord.VoiceChannel):
            return await interaction.response.send_message("الروم غير موجود.", ephemeral=True)
        await vch.edit(name=self.new_name.value)
        await interaction.response.send_message("✅ تم تغيير الاسم.", ephemeral=True)

class LimitModal(discord.ui.Modal, title="تحديد عدد الأعضاء"):
    limit = discord.ui.TextInput(label="العدد", placeholder="مثال: 5")

    def __init__(self, voice_id: int):
        super().__init__()
        self.voice_id = voice_id

    async def on_submit(self, interaction: discord.Interaction):
        vch = interaction.guild.get_channel(self.voice_id)
        if not isinstance(vch, discord.VoiceChannel):
            return await interaction.response.send_message("الروم غير موجود.", ephemeral=True)
        try:
            n = int(self.limit.value)
            if n < 0 or n > 99:
                raise ValueError()
        except ValueError:
            return await interaction.response.send_message("اكتب رقم صحيح (0-99).", ephemeral=True)
        await vch.edit(user_limit=n)
        await interaction.response.send_message("✅ تم تحديد العدد.", ephemeral=True)

class RegionModal(discord.ui.Modal, title="تغيير منطقة الروم"):
    region = discord.ui.TextInput(label="المنطقة", placeholder="auto / europe / us-central / singapore ...")

    def __init__(self, voice_id: int):
        super().__init__()
        self.voice_id = voice_id

    async def on_submit(self, interaction: discord.Interaction):
        vch = interaction.guild.get_channel(self.voice_id)
        if not isinstance(vch, discord.VoiceChannel):
            return await interaction.response.send_message("الروم غير موجود.", ephemeral=True)

        val = normalize_text(self.region.value)
        try:
            # "auto" => None
            await vch.edit(rtc_region=None if val in {"auto", "automatic", "none"} else val)
            await interaction.response.send_message("✅ تم تغيير المنطقة.", ephemeral=True)
        except Exception:
            await interaction.response.send_message("❌ ما قدرت أغيّر المنطقة (قد تكون قيمة غير مدعومة).", ephemeral=True)

class MemberPermModal(discord.ui.Modal, title="إعدادات عضو"):
    user_id = discord.ui.TextInput(label="ID العضو")

    def __init__(self, voice_id: int, mode: str):
        super().__init__()
        self.voice_id = voice_id
        self.mode = mode  # trust/untrust/ban/unban

    async def on_submit(self, interaction: discord.Interaction):
        vch = interaction.guild.get_channel(self.voice_id)
        if not isinstance(vch, discord.VoiceChannel):
            return await interaction.response.send_message("الروم غير موجود.", ephemeral=True)

        try:
            uid = int(self.user_id.value.strip())
        except ValueError:
            return await interaction.response.send_message("ID غير صحيح.", ephemeral=True)

        member = interaction.guild.get_member(uid)
        if not member:
            return await interaction.response.send_message("العضو غير موجود.", ephemeral=True)

        ow = vch.overwrites_for(member)

        if self.mode == "trust":
            ow.connect = True
            ow.view_channel = True
        elif self.mode == "untrust":
            ow.connect = None
            ow.view_channel = None
        elif self.mode == "ban":
            ow.connect = False
            ow.view_channel = True
            # إذا كان داخل الروم، نطرده
            if member.voice and member.voice.channel and member.voice.channel.id == vch.id:
                try:
                    await member.move_to(None)
                except discord.Forbidden:
                    pass
        elif self.mode == "unban":
            ow.connect = None
            ow.view_channel = None

        try:
            await vch.set_permissions(member, overwrite=ow)
            await interaction.response.send_message("✅ تم التحديث.", ephemeral=True)
        except discord.Forbidden:
            await interaction.response.send_message("❌ ما عندي صلاحية.", ephemeral=True)

class KickFromVoiceModal(discord.ui.Modal, title="طرد عضو من الروم"):
    user_id = discord.ui.TextInput(label="ID العضو")

    def __init__(self, voice_id: int):
        super().__init__()
        self.voice_id = voice_id

    async def on_submit(self, interaction: discord.Interaction):
        vch = interaction.guild.get_channel(self.voice_id)
        if not isinstance(vch, discord.VoiceChannel):
            return await interaction.response.send_message("الروم غير موجود.", ephemeral=True)

        try:
            uid = int(self.user_id.value.strip())
        except ValueError:
            return await interaction.response.send_message("ID غير صحيح.", ephemeral=True)

        member = interaction.guild.get_member(uid)
        if not member or not member.voice or not member.voice.channel or member.voice.channel.id != vch.id:
            return await interaction.response.send_message("العضو غير موجود داخل الروم.", ephemeral=True)

        try:
            await member.move_to(None)
            await interaction.response.send_message("✅ تم طرده من الروم.", ephemeral=True)
        except discord.Forbidden:
            await interaction.response.send_message("❌ ما عندي صلاحية.", ephemeral=True)

class TransferOwnerModal(discord.ui.Modal, title="نقل ملكية الروم"):
    user_id = discord.ui.TextInput(label="ID العضو الجديد")

    def __init__(self, voice_id: int):
        super().__init__()
        self.voice_id = voice_id

    async def on_submit(self, interaction: discord.Interaction):
        try:
            uid = int(self.user_id.value.strip())
        except ValueError:
            return await interaction.response.send_message("ID غير صحيح.", ephemeral=True)

        member = interaction.guild.get_member(uid)
        if not member:
            return await interaction.response.send_message("العضو غير موجود.", ephemeral=True)

        tr = temp_rooms.get(self.voice_id)
        if tr:
            tr.owner_id = uid
        await interaction.response.send_message("✅ تم نقل الملكية.", ephemeral=True)

# =========================
# EVENTS
# =========================
@bot.event
async def on_ready():
    # Persistent view
    # (يضمن بقاء الأزرار شغّالة حتى بعد ريستارت طالما الرسالة موجودة)
    # هنا نضيف نموذج عام عشان discord.py يسجل الـ custom_ids
    bot.add_view(VoiceDashboardView(voice_id=0))
    print(f"Bot2 logged in as {bot.user}")
    if not mute_watcher.is_running():
        mute_watcher.start()

@bot.event
async def on_message(message: discord.Message):
    if message.author.bot:
        return

    text = normalize_text(message.content)

    # 1) ردود تلقائية (مطابقة كاملة)
    for keys, reply in AUTO_REPLIES:
        if text in {normalize_text(k) for k in keys}:
            try:
                await message.reply(reply, mention_author=False)
            except discord.Forbidden:
                pass
            break

    # 2) فلترة الكلمات المحظورة
    if contains_banned_word(message.content):
        await safe_delete(message)

        # إذا سبق وانفك ميوت -> باند مباشرة
        if message.author.id in had_mute_before:
            await ban_member_second_time(message.author)
            return

        # عدّاد مخالفات
        uid = message.author.id
        warn_count[uid] = warn_count.get(uid, 0) + 1

        # DM تنبيه
        await safe_dm(message.author, "⚠️ تم حذف رسالتك لاحتوائها على كلمات مخالفة للقوانين. الرجاء الالتزام.")

        # ثالث مرة -> ميوت 24 ساعة
        if warn_count[uid] >= 3 and isinstance(message.author, discord.Member):
            await mute_member_24h(message.author)

        return

    await bot.process_commands(message)

@bot.event
async def on_voice_state_update(member: discord.Member, before: discord.VoiceState, after: discord.VoiceState):
    # إنشاء روم مؤقت عند دخول روم الإنشاء
    if after.channel and after.channel.id == CREATE_VOICE_CHANNEL_ID:
        create_ch = after.channel
        if not isinstance(create_ch, discord.VoiceChannel):
            return

        tr = await create_temp_room(member, create_ch)
        if tr:
            await post_dashboard(member.guild, tr)
        return

    # حذف الروم إذا صار فاضي
    if before.channel and isinstance(before.channel, discord.VoiceChannel):
        # إذا هذا روم مؤقت
        tr = temp_rooms.get(before.channel.id)
        if tr and len(before.channel.members) == 0:
            await delete_temp_room(member.guild, before.channel.id)

# =========================
# RUN
# =========================
if not TOKEN:
    raise RuntimeError("حط TOKEN في Railway Variables باسم TOKEN.")

bot.run(TOKEN)
