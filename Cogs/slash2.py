import asyncio
import datetime
import json
import os
import random
import re
import uuid
import discord
from discord import app_commands, ui
from discord.ext import commands
import pytz

try:
    from utils import is_allowed
except Exception:
    def is_allowed():
        def predicate(_interaction: discord.Interaction) -> bool:
            return True
        return app_commands.check(predicate)

if not hasattr(discord.ui, "LayoutView"):
    raise RuntimeError(
        "Components V2（LayoutView / Container）を使うには discord.py 2.6 以上が必要です。\n"
        'pip install -U "discord.py>=2.6" でアップデートしてください。'
    )

FREE_LOTTERY_DATA_FILE = "free_lottery_data.json"
PANEL_DEV_TEXT = "Dev.@_4xl1"
PANEL_TEXT_LIMIT = 3900
NO_PING = discord.AllowedMentions.none()
JST = pytz.timezone("Asia/Tokyo")
RESTOCK_THRESHOLD = 100
CHANNEL_RENAME_COOLDOWN_SEC = 300
_last_channel_rename_at: dict[int, float] = {}


def _today_jst() -> str:
    return datetime.datetime.now(JST).strftime("%Y-%m-%d")


def load_lottery_data() -> dict:
    if os.path.exists(FREE_LOTTERY_DATA_FILE):
        try:
            with open(FREE_LOTTERY_DATA_FILE, "r", encoding="utf-8") as f:
                data = json.load(f)
                return data if isinstance(data, dict) else {}
        except (OSError, json.JSONDecodeError):
            return {}
    return {}


def save_lottery_data(data: dict) -> None:
    tmp_path = f"{FREE_LOTTERY_DATA_FILE}.tmp"
    with open(tmp_path, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=4, ensure_ascii=False)
    os.replace(tmp_path, FREE_LOTTERY_DATA_FILE)


def _clip(text: str, limit: int) -> str:
    text = str(text or "")
    return text if len(text) <= limit else text[: max(0, limit - 1)] + "…"


def _pack_action_rows(items) -> list:
    rows = []
    row = None
    count = 0
    for item in items:
        if isinstance(item, discord.ui.Button):
            if row is None or count >= 5:
                row = discord.ui.ActionRow()
                rows.append(row)
                count = 0
            row.add_item(item)
            count += 1
        else:
            select_row = discord.ui.ActionRow()
            select_row.add_item(item)
            rows.append(select_row)
            row = None
            count = 0
    return rows


def build_panel_layout(
    title,
    description=None,
    *,
    color=None,
    fields=None,
    items=None,
    footer=None,
    mention=None,
    image_url=None,
    thumbnail_url=None,
    timeout=None,
    container_blocks=None,
    outside_items=None,
    include_dev_footer=True,
):
    """COMPONENTS V2 パネル共通ビルダー（Container 方式・タイトルなし説明のみ対応）"""
    head = f"## **{str(title).strip()}**" if title else ""
    blocks = []
    if description:
        blocks.append(str(description))
    for name, value in (fields or []):
        blocks.append(f"**{name}**\n{value}" if name else str(value))
    body = "\n\n".join(blocks)
    text = head + (("\n" if head else "") + body if body else "")

    foot_parts = []
    if footer:
        foot_parts.append(str(footer))
    if include_dev_footer and PANEL_DEV_TEXT and PANEL_DEV_TEXT not in (footer or ""):
        foot_parts.append(PANEL_DEV_TEXT)
    foot_text = "\n".join(f"-# {line}" for line in " | ".join(foot_parts).splitlines()) if foot_parts else ""

    budget = PANEL_TEXT_LIMIT - len(foot_text) - len(mention or "")
    text = _clip(text, max(200, budget)) or "\u200b"

    rows = _pack_action_rows(items or [])

    container = discord.ui.Container(accent_colour=color)
    if thumbnail_url and hasattr(discord.ui, "Section"):
        container.add_item(
            discord.ui.Section(
                discord.ui.TextDisplay(text),
                accessory=discord.ui.Thumbnail(thumbnail_url),
            )
        )
    else:
        if text != "\u200b" or not container_blocks:
            container.add_item(discord.ui.TextDisplay(text))

    if container_blocks:
        for blk in container_blocks:
            if blk is not None:
                container.add_item(blk)

    if image_url:
        if hasattr(discord.ui, "MediaGallery") and hasattr(discord.ui, "MediaGalleryItem"):
            container.add_item(discord.ui.MediaGallery(discord.ui.MediaGalleryItem(image_url)))
        else:
            container.add_item(discord.ui.TextDisplay(f"[画像]({image_url})"))

    if rows:
        container.add_item(discord.ui.Separator())
        for row in rows:
            container.add_item(row)

    if foot_text:
        container.add_item(discord.ui.Separator())
        container.add_item(discord.ui.TextDisplay(foot_text))

    layout = discord.ui.LayoutView(timeout=timeout)
    if mention:
        layout.add_item(discord.ui.TextDisplay(mention))
    layout.add_item(container)

    if outside_items:
        for out_row in _pack_action_rows(outside_items):
            layout.add_item(out_row)

    return layout


async def edit_panel_message(message: discord.Message, layout: discord.ui.LayoutView) -> None:
    try:
        await message.edit(view=layout, allowed_mentions=NO_PING)
    except discord.HTTPException as e:
        if e.status != 400:
            raise
        await message.edit(content=None, embed=None, view=layout, allowed_mentions=NO_PING)


def _get_user_daily_used(entry: dict, user_id: int) -> int:
    today = _today_jst()
    usage = entry.setdefault("daily_usage", {})
    user_rec = usage.get(str(user_id))
    if not isinstance(user_rec, dict) or user_rec.get("date") != today:
        return 0
    return max(0, int(user_rec.get("count", 0)))


def _consume_user_daily(entry: dict, user_id: int) -> tuple[int, int]:
    """(本日使用回数, 本日残り回数) を返す"""
    daily_limit = max(1, int(entry.get("daily_limit", 1)))
    today = _today_jst()
    usage = entry.setdefault("daily_usage", {})
    user_rec = usage.get(str(user_id))
    if not isinstance(user_rec, dict) or user_rec.get("date") != today:
        user_rec = {"date": today, "count": 0}
    used = int(user_rec.get("count", 0)) + 1
    user_rec["count"] = used
    usage[str(user_id)] = user_rec
    return used, max(0, daily_limit - used)


def _build_counter_channel_name(base_name: str, count: int) -> str:
    clean = re.sub(r"\s*-\d+$", "", str(base_name or "無料くじログ")).strip() or "無料くじログ"
    suffix = f" -{int(count)}"
    return f"{clean[: max(1, 100 - len(suffix))]}{suffix}"


async def sync_log_channel_counter(guild: discord.Guild | None, entry: dict, *, force: bool = False) -> None:
    """チャンネル名の右に -1 形式でカウント同期（429回避のためクールダウン＋非同期実行）"""
    if guild is None:
        return
    log_channel_id = entry.get("log_channel_id")
    if not log_channel_id:
        return
    ch_id = int(log_channel_id)
    channel = guild.get_channel(ch_id)
    if not isinstance(channel, discord.TextChannel):
        return

    if not entry.get("log_channel_base_name"):
        entry["log_channel_base_name"] = re.sub(r"\s*-\d+$", "", channel.name).strip() or channel.name

    target_name = _build_counter_channel_name(entry["log_channel_base_name"], int(entry.get("draw_count", 0)))
    if channel.name == target_name:
        return

    now = datetime.datetime.now(datetime.timezone.utc).timestamp()
    last_at = _last_channel_rename_at.get(ch_id, 0.0)
    if not force and (now - last_at) < CHANNEL_RENAME_COOLDOWN_SEC:
        return

    _last_channel_rename_at[ch_id] = now

    async def _do_rename():
        try:
            await asyncio.wait_for(channel.edit(name=target_name), timeout=5.0)
        except Exception:
            pass

    asyncio.create_task(_do_rename())


def build_lottery_panel_layout(lottery_id: str, entry: dict, cog) -> discord.ui.LayoutView:
    """無料くじパネル（Container 方式・100枚未満で在庫補充有効）"""
    daily_limit = max(1, int(entry.get("daily_limit", 1)))
    remaining_tickets = max(0, int(entry.get("remaining_tickets", 0)))
    can_restock = remaining_tickets < RESTOCK_THRESHOLD

    draw_btn = ui.Button(
        label="くじを引く",
        emoji="🎉",
        style=discord.ButtonStyle.success,
        custom_id=f"free_lottery_draw:{lottery_id}",
    )
    draw_btn.callback = cog.on_draw_button

    restock_btn = ui.Button(
        label="在庫補充",
        emoji="📦",
        style=discord.ButtonStyle.primary,
        disabled=not can_restock,
        custom_id=f"free_lottery_restock:{lottery_id}",
    )
    restock_btn.callback = cog.on_restock_button

    description = (
        "無料で引けるPayくじです！当たった場合はチケットにお越しください！\n\n"
        f"⚠️ **1日に引ける回数** **{daily_limit}個**\n"
        f"📦 **残りくじの枚数** **{remaining_tickets}個**"
    )

    return build_panel_layout(
        "🎁無料くじ",
        description,
        color=discord.Color.green(),
        items=[draw_btn, restock_btn],
        footer=f"Lottery ID: {lottery_id}",
        include_dev_footer=False,
        timeout=None,
    )


def build_lottery_log_layout(
    user: discord.abc.User,
    is_win: bool,
    remaining_daily: int,
    daily_limit: int,
    remaining_tickets: int,
    win_prize_label: str = "あたり",
) -> discord.ui.LayoutView:
    """ログ/DM用（タイトルなし・説明のみ）"""
    result_line = f"# 🎉{win_prize_label}" if is_win else "# 🥀ハズレ"
    avatar_url = user.display_avatar.url if getattr(user, "display_avatar", None) else None

    body = (
        "## 💸無料くじ引き💸\n"
        f"購入者 {user.mention}\n"
        "### 🏆結果は、、、\n\n"
        f"{result_line}\n\n"
        f"本日引ける枚数 {remaining_daily}/{daily_limit}個\n"
        f"残り枚数     {remaining_tickets}枚\n\n"
        "次回もお楽しみに♪"
    )

    return build_panel_layout(
        None,
        body,
        color=discord.Color.gold() if is_win else discord.Color.blurple(),
        thumbnail_url=avatar_url,
        include_dev_footer=False,
        timeout=None,
    )


def build_lottery_reply_text(
    is_win: bool,
    remaining_daily: int,
    daily_limit: int,
    remaining_tickets: int,
    win_prize_label: str = "あたり",
) -> str:
    """引いた後のメッセージ"""
    result_line = f"# 🎉{win_prize_label}" if is_win else "# 🥀ハズレ"
    return (
        "## 💸無料くじ引き💸\n"
        "### 🏆結果は、、、\n\n"
        f"{result_line}\n\n"
        f"本日引ける枚数 {remaining_daily}/{daily_limit}個\n"
        f"残り枚数    {remaining_tickets}枚\n\n"
        "次回もお楽しみに！\n"
        "-# 回数リセット: 毎日0時（日本時間）"
    )


def build_daily_limit_message(daily_limit: int, used_today: int) -> str:
    return (
        f"❌ 本日の上限に達しています（上限: {daily_limit}回 / 本日: {used_today}回）。\n"
        "※回数は **毎日0時（日本時間）** にリセットされます。"
    )


async def refresh_lottery_panel(bot: commands.Bot, lottery_id: str) -> None:
    data = load_lottery_data()
    entry = data.get(lottery_id)
    if not isinstance(entry, dict):
        return
    ch_id = entry.get("panel_channel_id")
    msg_id = entry.get("panel_message_id")
    if not ch_id or not msg_id:
        return
    channel = bot.get_channel(int(ch_id))
    if channel is None:
        try:
            channel = await bot.fetch_channel(int(ch_id))
        except Exception:
            return
    cog = bot.get_cog("FreeLotteryCog")
    if cog is None:
        return
    try:
        message = await channel.fetch_message(int(msg_id))
        layout = build_lottery_panel_layout(lottery_id, entry, cog)
        await edit_panel_message(message, layout)
    except Exception:
        pass


class RestockModal(ui.Modal, title="無料くじ在庫補充"):
    def __init__(self, lottery_id: str, cog: "FreeLotteryCog"):
        super().__init__(timeout=180)
        self.lottery_id = lottery_id
        self.cog = cog
        self.add_count = ui.TextInput(
            label="補充する枚数",
            placeholder="例: 500",
            required=True,
            max_length=7,
        )
        self.add_item(self.add_count)

    async def on_submit(self, interaction: discord.Interaction):
        raw = (self.add_count.value or "").strip()
        if not raw.isdigit() or int(raw) <= 0:
            return await interaction.response.send_message("1以上の半角数字を入力してください。", ephemeral=True)
        amount = int(raw)

        data = load_lottery_data()
        entry = data.get(self.lottery_id)
        if not isinstance(entry, dict):
            return await interaction.response.send_message("くじデータが見つかりません。", ephemeral=True)

        entry["remaining_tickets"] = int(entry.get("remaining_tickets", 0)) + amount
        save_lottery_data(data)

        await refresh_lottery_panel(self.cog.bot, self.lottery_id)
        await interaction.response.send_message(
            f"✅ `{amount}` 枚を補充しました（残り: `{entry['remaining_tickets']}` 枚）。",
            ephemeral=True,
        )


class FreeLotteryCog(commands.Cog):
    def __init__(self, bot: commands.Bot):
        self.bot = bot

    async def cog_load(self):
        data = load_lottery_data()
        for lottery_id, entry in data.items():
            if isinstance(entry, dict):
                view = build_lottery_panel_layout(lottery_id, entry, self)
                self.bot.add_view(view)

    async def on_draw_button(self, interaction: discord.Interaction):
        await interaction.response.defer(ephemeral=True)

        custom_id = (interaction.data or {}).get("custom_id", "")
        lottery_id = custom_id.split(":", 1)[1] if ":" in custom_id else ""

        data = load_lottery_data()
        entry = data.get(lottery_id)
        if not isinstance(entry, dict):
            return await interaction.followup.send("このくじパネルのデータが見つかりません。", ephemeral=True)

        remaining_tickets = int(entry.get("remaining_tickets", 0))
        if remaining_tickets <= 0:
            return await interaction.followup.send("残りくじがなくなりました。在庫補充をお待ちください。", ephemeral=True)

        daily_limit = max(1, int(entry.get("daily_limit", 1)))
        used_today = _get_user_daily_used(entry, interaction.user.id)
        if used_today >= daily_limit:
            return await interaction.followup.send(
                build_daily_limit_message(daily_limit, used_today),
                ephemeral=True,
            )

        winning_tickets = max(0, int(entry.get("winning_tickets", 0)))
        effective_wins = min(winning_tickets, remaining_tickets)
        is_win = random.randrange(remaining_tickets) < effective_wins

        entry["remaining_tickets"] = remaining_tickets - 1
        if is_win:
            entry["winning_tickets"] = max(0, winning_tickets - 1)
        entry["draw_count"] = int(entry.get("draw_count", 0)) + 1
        _, remaining_daily = _consume_user_daily(entry, interaction.user.id)

        data[lottery_id] = entry
        save_lottery_data(data)

        log_layout = build_lottery_log_layout(
            user=interaction.user,
            is_win=is_win,
            remaining_daily=remaining_daily,
            daily_limit=daily_limit,
            remaining_tickets=entry["remaining_tickets"],
            win_prize_label=entry.get("win_label", "あたり"),
        )

        log_channel_id = entry.get("log_channel_id")
        if log_channel_id and interaction.guild:
            log_ch = interaction.guild.get_channel(int(log_channel_id))
            if isinstance(log_ch, discord.TextChannel):
                try:
                    await log_ch.send(view=log_layout, allowed_mentions=NO_PING)
                except discord.HTTPException:
                    pass
            await sync_log_channel_counter(interaction.guild, entry)

        try:
            await interaction.user.send(view=log_layout, allowed_mentions=NO_PING)
        except Exception:
            pass

        await refresh_lottery_panel(self.bot, lottery_id)

        reply_text = build_lottery_reply_text(
            is_win=is_win,
            remaining_daily=remaining_daily,
            daily_limit=daily_limit,
            remaining_tickets=entry["remaining_tickets"],
            win_prize_label=entry.get("win_label", "あたり"),
        )
        await interaction.followup.send(reply_text, ephemeral=True)

    async def on_restock_button(self, interaction: discord.Interaction):
        custom_id = (interaction.data or {}).get("custom_id", "")
        lottery_id = custom_id.split(":", 1)[1] if ":" in custom_id else ""

        data = load_lottery_data()
        entry = data.get(lottery_id)
        if not isinstance(entry, dict):
            return await interaction.response.send_message("このくじパネルのデータが見つかりません。", ephemeral=True)

        if int(entry.get("remaining_tickets", 0)) >= RESTOCK_THRESHOLD:
            return await interaction.response.send_message(
                f"残り枚数が {RESTOCK_THRESHOLD} 枚未満になったときのみ在庫補充できます。",
                ephemeral=True,
            )

        await interaction.response.send_modal(RestockModal(lottery_id, self))

    @app_commands.command(name="無料くじパネル", description="無料くじパネルを設置します")
    @is_allowed()
    @app_commands.describe(
        daily_limit="1日に引ける数",
        winning_tickets="あたりの数",
        total_tickets="何枚入れるか",
        log_channel="引いたログを送信するチャンネル",
    )
    async def lottery_panel(
        self,
        interaction: discord.Interaction,
        daily_limit: app_commands.Range[int, 1, 100],
        winning_tickets: app_commands.Range[int, 0, 1000000],
        total_tickets: app_commands.Range[int, 1, 1000000],
        log_channel: discord.TextChannel,
    ):
        await interaction.response.defer(ephemeral=True)

        if interaction.channel is None or interaction.guild is None:
            return await interaction.followup.send("サーバーのチャンネル内で実行してください。", ephemeral=True)

        if winning_tickets > total_tickets:
            return await interaction.followup.send("あたりの数は総枚数以下にしてください。", ephemeral=True)

        lottery_id = uuid.uuid4().hex[:10]
        base_name = re.sub(r"\s*-\d+$", "", log_channel.name).strip() or log_channel.name

        data = load_lottery_data()
        entry = {
            "guild_id": interaction.guild.id,
            "panel_channel_id": interaction.channel.id,
            "panel_message_id": None,
            "log_channel_id": log_channel.id,
            "log_channel_base_name": base_name,
            "daily_limit": int(daily_limit),
            "winning_tickets": int(winning_tickets),
            "remaining_tickets": int(total_tickets),
            "draw_count": 0,
            "daily_usage": {},
            "win_label": "あたり",
        }

        layout = build_lottery_panel_layout(lottery_id, entry, self)
        sent = await interaction.channel.send(view=layout, allowed_mentions=NO_PING)

        entry["panel_message_id"] = sent.id
        data[lottery_id] = entry
        save_lottery_data(data)

        await interaction.followup.send(
            f"✅ 無料くじパネルを設置しました（ID: `{lottery_id}` / ログ: {log_channel.mention}）。",
            ephemeral=True,
        )

    @app_commands.command(
        name="free-lottery-adjust",
        description="無料くじ追加・減量（枚数の増減・ログチャンネル変更）",
    )
    @is_allowed()
    @app_commands.describe(
        lottery_id="対象のLottery ID",
        delta="増減する枚数（例: 500 で追加、-100 で減量）",
        winning_delta="あたり枚数の増減（任意）",
        log_channel="ログ送信先チャンネルを変更する場合に指定（任意）",
    )
    async def lottery_adjust(
        self,
        interaction: discord.Interaction,
        lottery_id: str,
        delta: int,
        winning_delta: int = 0,
        log_channel: discord.TextChannel | None = None,
    ):
        await interaction.response.defer(ephemeral=True)

        data = load_lottery_data()
        entry = data.get(lottery_id)
        if not isinstance(entry, dict):
            return await interaction.followup.send("指定された Lottery ID が見つかりません。", ephemeral=True)

        new_remaining = max(0, int(entry.get("remaining_tickets", 0)) + int(delta))
        new_wins = max(0, int(entry.get("winning_tickets", 0)) + int(winning_delta))
        if new_wins > new_remaining:
            new_wins = new_remaining

        entry["remaining_tickets"] = new_remaining
        entry["winning_tickets"] = new_wins

        if log_channel is not None:
            entry["log_channel_id"] = log_channel.id
            entry["log_channel_base_name"] = re.sub(r"\s*-\d+$", "", log_channel.name).strip() or log_channel.name

        data[lottery_id] = entry
        save_lottery_data(data)

        await refresh_lottery_panel(self.bot, lottery_id)

        sign = "+" if delta >= 0 else ""
        await interaction.followup.send(
            f"✅ `{lottery_id}` を更新しました（枚数: `{sign}{delta}` → 残り `{new_remaining}` 枚 / あたり `{new_wins}` 枚）。",
            ephemeral=True,
        )


def _check_member_hierarchy(interaction: discord.Interaction, target: discord.Member, action_label: str) -> str | None:
    guild = interaction.guild
    actor = interaction.user
    if guild is None or not isinstance(actor, discord.Member):
        return "サーバー内で実行してください。"
    if target.id == actor.id:
        return f"自分自身を{action_label}することはできません。"
    if target.id == guild.owner_id:
        return f"サーバーオーナーを{action_label}することはできません。"
    if actor.id != guild.owner_id and target.top_role >= actor.top_role:
        return f"あなたより上位（または同位）のロールを持つユーザーを{action_label}することはできません。"
    me = guild.me
    if me is not None and target.top_role >= me.top_role:
        return f"Botより上位（または同位）のロールを持つユーザーを{action_label}することはできません。"
    return None


class ModerationCog(commands.Cog):
    def __init__(self, bot: commands.Bot):
        self.bot = bot

    @app_commands.command(name="キック", description="指定したユーザーをサーバーからキックします")
    @app_commands.guild_only()
    @app_commands.default_permissions(kick_members=True)
    @is_allowed()
    @app_commands.describe(user="キックするユーザー", reason="理由（任意）")
    async def kick_user(
        self,
        interaction: discord.Interaction,
        user: discord.Member,
        reason: str | None = None,
    ):
        err = _check_member_hierarchy(interaction, user, "キック")
        if err:
            return await interaction.response.send_message(f"❌ {err}", ephemeral=True)

        audit_reason = (reason or "理由未記載").strip()[:512]
        try:
            await user.kick(reason=audit_reason)
        except discord.Forbidden:
            return await interaction.response.send_message("❌ キック権限が不足しています。", ephemeral=True)
        except discord.HTTPException as e:
            return await interaction.response.send_message(f"❌ キックに失敗しました: {e}", ephemeral=True)

        layout = build_panel_layout(
            "👢 ユーザーをキックしました",
            f"**対象:** {user.mention} (`{user.id}`)\n**実行者:** {interaction.user.mention}\n**理由:** {audit_reason}",
            color=discord.Color.orange(),
            include_dev_footer=False,
        )
        await interaction.response.send_message(view=layout, allowed_mentions=NO_PING, ephemeral=True)

    @app_commands.command(name="ban", description="指定したユーザーをサーバーからBANします")
    @app_commands.guild_only()
    @app_commands.default_permissions(ban_members=True)
    @is_allowed()
    @app_commands.describe(
        user="BANするユーザー",
        delete_message_days="削除する過去メッセージの日数（0〜7日）",
        reason="理由（任意）",
    )
    async def ban_user(
        self,
        interaction: discord.Interaction,
        user: discord.Member,
        delete_message_days: app_commands.Range[int, 0, 7] = 0,
        reason: str | None = None,
    ):
        err = _check_member_hierarchy(interaction, user, "BAN")
        if err:
            return await interaction.response.send_message(f"❌ {err}", ephemeral=True)

        audit_reason = (reason or "理由未記載").strip()[:512]
        try:
            await user.ban(
                delete_message_seconds=int(delete_message_days) * 86400,
                reason=audit_reason,
            )
        except discord.Forbidden:
            return await interaction.response.send_message("❌ BAN権限が不足しています。", ephemeral=True)
        except discord.HTTPException as e:
            return await interaction.response.send_message(f"❌ BANに失敗しました: {e}", ephemeral=True)

        layout = build_panel_layout(
            "🔨 ユーザーをBANしました",
            (
                f"**対象:** {user.mention} (`{user.id}`)\n"
                f"**実行者:** {interaction.user.mention}\n"
                f"**メッセージ削除:** {delete_message_days}日分\n"
                f"**理由:** {audit_reason}"
            ),
            color=discord.Color.red(),
            include_dev_footer=False,
        )
        await interaction.response.send_message(view=layout, allowed_mentions=NO_PING, ephemeral=True)

    @app_commands.command(name="ニックネーム設定", description="指定したユーザーのサーバーニックネームを設定します")
    @app_commands.guild_only()
    @app_commands.default_permissions(manage_nicknames=True)
    @is_allowed()
    @app_commands.describe(
        user="対象ユーザー",
        nickname="新しいニックネーム（空欄または「解除」でリセット）",
    )
    async def set_nickname(
        self,
        interaction: discord.Interaction,
        user: discord.Member,
        nickname: str | None = None,
    ):
        guild = interaction.guild
        actor = interaction.user
        if guild is None or not isinstance(actor, discord.Member):
            return await interaction.response.send_message("❌ サーバー内で実行してください。", ephemeral=True)

        if actor.id != guild.owner_id and user.id != actor.id and user.top_role >= actor.top_role:
            return await interaction.response.send_message(
                "❌ あなたより上位（または同位）のロールを持つユーザーのニックネームは変更できません。",
                ephemeral=True,
            )
        if guild.me is not None and user.top_role >= guild.me.top_role:
            return await interaction.response.send_message(
                "❌ Botより上位（または同位）のロールを持つユーザーのニックネームは変更できません。",
                ephemeral=True,
            )

        cleaned = (nickname or "").strip()
        new_nick = None if (not cleaned or cleaned in {"解除", "リセット", "none", "None"}) else cleaned[:32]

        try:
            await user.edit(nick=new_nick, reason=f"Set by {actor} ({actor.id})")
        except discord.Forbidden:
            return await interaction.response.send_message("❌ ニックネーム管理権限が不足しています。", ephemeral=True)
        except discord.HTTPException as e:
            return await interaction.response.send_message(f"❌ ニックネーム変更に失敗しました: {e}", ephemeral=True)

        nick_display = f"`{new_nick}`" if new_nick else "解除（元の表示名）"
        layout = build_panel_layout(
            "🏷️ ニックネームを更新しました",
            f"**対象:** {user.mention} (`{user.id}`)\n**設定内容:** {nick_display}\n**実行者:** {actor.mention}",
            color=discord.Color.blurple(),
            include_dev_footer=False,
        )
        await interaction.response.send_message(view=layout, allowed_mentions=NO_PING, ephemeral=True)

    @app_commands.command(name="timeout", description="指定したユーザーをタイムアウトします")
    @app_commands.guild_only()
    @app_commands.default_permissions(moderate_members=True)
    @is_allowed()
    @app_commands.describe(
        user="タイムアウトするユーザー",
        minutes="タイムアウト時間（分・1〜40320分 / 最大28日）",
        reason="理由（任意）",
    )
    async def timeout_user(
        self,
        interaction: discord.Interaction,
        user: discord.Member,
        minutes: app_commands.Range[int, 1, 40320] = 10,
        reason: str | None = None,
    ):
        err = _check_member_hierarchy(interaction, user, "タイムアウト")
        if err:
            return await interaction.response.send_message(f"❌ {err}", ephemeral=True)

        audit_reason = (reason or "理由未記載").strip()[:512]
        until = discord.utils.utcnow() + datetime.timedelta(minutes=int(minutes))
        try:
            await user.timeout(until, reason=audit_reason)
        except discord.Forbidden:
            return await interaction.response.send_message("❌ メンバーのモデレート権限が不足しています。", ephemeral=True)
        except discord.HTTPException as e:
            return await interaction.response.send_message(f"❌ タイムアウトに失敗しました: {e}", ephemeral=True)

        until_jst = until.astimezone(JST).strftime("%Y-%m-%d %H:%M:%S JST")
        layout = build_panel_layout(
            "⏳ ユーザーをタイムアウトしました",
            (
                f"**対象:** {user.mention} (`{user.id}`)\n"
                f"**期間:** {minutes}分\n"
                f"**解除予定:** {until_jst}\n"
                f"**実行者:** {interaction.user.mention}\n"
                f"**理由:** {audit_reason}"
            ),
            color=discord.Color.gold(),
            include_dev_footer=False,
        )
        await interaction.response.send_message(view=layout, allowed_mentions=NO_PING, ephemeral=True)

    @app_commands.command(name="タイムアウト解除", description="指定したユーザーのタイムアウトを解除します")
    @app_commands.guild_only()
    @app_commands.default_permissions(moderate_members=True)
    @is_allowed()
    @app_commands.describe(user="タイムアウトを解除するユーザー", reason="理由（任意）")
    async def untimeout_user(
        self,
        interaction: discord.Interaction,
        user: discord.Member,
        reason: str | None = None,
    ):
        audit_reason = (reason or "理由未記載").strip()[:512]
        try:
            await user.timeout(None, reason=audit_reason)
        except discord.Forbidden:
            return await interaction.response.send_message("❌ メンバーのモデレート権限が不足しています。", ephemeral=True)
        except discord.HTTPException as e:
            return await interaction.response.send_message(f"❌ タイムアウト解除に失敗しました: {e}", ephemeral=True)

        layout = build_panel_layout(
            "✅ タイムアウトを解除しました",
            f"**対象:** {user.mention} (`{user.id}`)\n**実行者:** {interaction.user.mention}\n**理由:** {audit_reason}",
            color=discord.Color.green(),
            include_dev_footer=False,
        )
        await interaction.response.send_message(view=layout, allowed_mentions=NO_PING, ephemeral=True)

    @app_commands.command(name="ban解除", description="指定したユーザーIDのユーザーのBANを解除します")
    @app_commands.guild_only()
    @app_commands.default_permissions(ban_members=True)
    @is_allowed()
    @app_commands.describe(user_id="BANを解除するユーザーID（半角数字）", reason="理由（任意）")
    async def unban_user(
        self,
        interaction: discord.Interaction,
        user_id: str,
        reason: str | None = None,
    ):
        guild = interaction.guild
        if guild is None:
            return await interaction.response.send_message("❌ サーバー内で実行してください。", ephemeral=True)

        raw_id = user_id.strip()
        if not raw_id.isdigit():
            return await interaction.response.send_message("❌ 有効なユーザーID（半角数字）を指定してください。", ephemeral=True)

        target_obj = discord.Object(id=int(raw_id))
        audit_reason = (reason or "理由未記載").strip()[:512]
        try:
            await guild.unban(target_obj, reason=audit_reason)
        except discord.NotFound:
            return await interaction.response.send_message("❌ 指定されたユーザーIDのBAN情報が見つかりません。", ephemeral=True)
        except discord.Forbidden:
            return await interaction.response.send_message("❌ BAN解除権限が不足しています。", ephemeral=True)
        except discord.HTTPException as e:
            return await interaction.response.send_message(f"❌ BAN解除に失敗しました: {e}", ephemeral=True)

        layout = build_panel_layout(
            "🔓 BANを解除しました",
            f"**対象ID:** `{raw_id}`\n**実行者:** {interaction.user.mention}\n**理由:** {audit_reason}",
            color=discord.Color.teal(),
            include_dev_footer=False,
        )
        await interaction.response.send_message(view=layout, allowed_mentions=NO_PING, ephemeral=True)

    @app_commands.command(name="botメッセージ送信", description="指定したメッセージをBotがそのまま送信します（カスタム絵文字対応）")
    @app_commands.guild_only()
    @app_commands.default_permissions(manage_messages=True)
    @is_allowed()
    @app_commands.describe(
        message="送信するメッセージ（<:絵文字名:ID>、<@ID>、<@&ID>、改行 \\n も使えます）",
        channel="送信先チャンネル（省略時は現在のチャンネル）",
        allow_everyone="@everyone / @here のメンションを許可するか（既定: しない）",
    )
    async def send_bot_message(
        self,
        interaction: discord.Interaction,
        message: str,
        channel: discord.TextChannel | None = None,
        allow_everyone: bool = False,
    ):
        target_channel = channel or interaction.channel
        if not isinstance(target_channel, (discord.TextChannel, discord.Thread)):
            return await interaction.response.send_message(
                "❌ テキストチャンネルまたはスレッドを指定してください。",
                ephemeral=True,
            )

        content = message.replace("\r\n", "\n").replace("\\n", "\n")
        if not content.strip():
            return await interaction.response.send_message("❌ 空のメッセージは送信できません。", ephemeral=True)

        if len(content) > 2000:
            return await interaction.response.send_message(
                "❌ メッセージは2000文字以内で入力してください。",
                ephemeral=True,
            )

        mentions = discord.AllowedMentions(
            users=True,
            roles=True,
            everyone=bool(allow_everyone),
        )

        try:
            await target_channel.send(content=content, allowed_mentions=mentions)
        except discord.Forbidden:
            return await interaction.response.send_message(
                f"❌ {target_channel.mention} にメッセージを送信する権限がありません。",
                ephemeral=True,
            )
        except discord.HTTPException as e:
            return await interaction.response.send_message(f"❌ 送信に失敗しました: {e}", ephemeral=True)

        await interaction.response.send_message(
            f"✅ {target_channel.mention} にメッセージを送信しました。",
            ephemeral=True,
        )


async def setup(bot: commands.Bot):
    await bot.add_cog(FreeLotteryCog(bot))
    await bot.add_cog(ModerationCog(bot))