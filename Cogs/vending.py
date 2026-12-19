import discord
from discord.ext import commands
from discord import app_commands, ui
import json
import os
import uuid
import re
import string
from utils import is_allowed
import paypayu
import random
import datetime
import pytz

VENDING_DATA_FILE = "vending_data.json"
PAYPAY_DATA_FILE = "paypay_data.json"
STOCK_DIR_BASE = "stock_files"
STOCK_NOTIFICATION_DATA_FILE = "stock_notification_data.json"
COUPON_DATA_FILE = "coupon_data.json"
ROLE_ASSIGNMENT_DATA_FILE = "role_assignment_data.json"
PURCHASE_VOUCH_CHANNELS_FILE = "purchase_vouch_channels.json"


def load_purchase_vouch_channels():
    data = load_json(PURCHASE_VOUCH_CHANNELS_FILE) if "load_json" in globals() else {}
    return data if isinstance(data, dict) else {}


def save_purchase_vouch_channels(data):
    with open(PURCHASE_VOUCH_CHANNELS_FILE, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=4)

BOT_OWNER_ID = 1522560755856183298

STOCK_DIR = "stock_files"
os.makedirs(STOCK_DIR, exist_ok=True)
os.makedirs(STOCK_DIR_BASE, exist_ok=True)

stock_file_path = os.path.join(
    STOCK_DIR,
    f"{uuid.uuid4()}.txt"
)


# =========================================================
# COMPONENTS V2 パネル共通ビルダー（Container 方式）
#   ※ discord.py 2.6 以降が必要です
#   ※ Components V2 のメッセージには content / embed を同時に付けられません
# =========================================================

if not hasattr(discord.ui, "LayoutView"):
    raise RuntimeError(
        "Components V2（LayoutView / Container）を使うには discord.py 2.6 以上が必要です。\n"
        "pip install -U \"discord.py>=2.6\" でアップデートしてください。"
    )

PANEL_DEV_TEXT = "Dev.@_4xl1"
PANEL_TEXT_LIMIT = 3900
NO_PING = discord.AllowedMentions.none()
PING_USERS_ROLES = discord.AllowedMentions(users=True, roles=True, everyone=False)


def upper_title(text) -> str:
    """英字を大文字にする（<@123> や <:emoji:123> / <a:emoji:123> のような <...> の中身は壊さない）"""
    parts = re.split(r"(<[^>\n]*>)", str(text or ""))
    return "".join(
        p if (len(p) > 1 and p.startswith("<") and p.endswith(">")) else p.upper()
        for p in parts
    )


def _clip(text: str, limit: int) -> str:
    return text if len(text) <= limit else text[: max(0, limit - 1)] + "…"


def to_blockquote(text: str) -> str:
    """複数行テキストの各行頭に縦線（> ）を付ける"""
    lines = str(text or "").splitlines()
    if not lines:
        return ""
    return "\n".join(f"> {line}" if line.strip() else ">" for line in lines)


def resolve_custom_emojis(text: str, guild: discord.Guild | None) -> str:
    """
    :emoji: 形式の絵文字をギルド内の通常・アニメーション絵文字（<a:name:id> / <:name:id>）へ変換する。
    すでに <a:name:id> / <:name:id> になっているものはそのまま保持する。
    """
    if not text or guild is None:
        return text or ""

    emoji_map: dict[str, str] = {}
    for em in getattr(guild, "emojis", []):
        name = getattr(em, "name", None)
        if not name:
            continue
        formatted = f"<a:{name}:{em.id}>" if getattr(em, "animated", False) else f"<:{name}:{em.id}>"
        if name not in emoji_map or getattr(em, "animated", False):
            emoji_map[name] = formatted

    def _replace(match: re.Match) -> str:
        full = match.group(0)
        if full.startswith("<"):
            return full
        name = match.group(1)
        return emoji_map.get(name, full)

    pattern = re.compile(r"<a?:[A-Za-z0-9_]+:[0-9]+>|:([A-Za-z0-9_]+):")
    return pattern.sub(_replace, str(text))


def split_guide_pages(text: str, page_size: int = 1200) -> list[str]:
    """使い方・規約テキストをページ送り用に分割する"""
    raw = str(text or "").strip()
    if not raw:
        return ["使い方・規約は登録されていません。"]

    pages: list[str] = []
    current = ""
    for line in raw.splitlines():
        candidate = f"{current}\n{line}" if current else line
        if len(candidate) <= page_size:
            current = candidate
        else:
            if current:
                pages.append(current)
                current = ""
            while len(line) > page_size:
                pages.append(line[:page_size])
                line = line[page_size:]
            current = line
    if current:
        pages.append(current)
    return pages or ["使い方・規約は登録されていません。"]


def format_stock_items_csv(raw_text: str) -> str:
    """在庫内容を改行・カンマ・読点区切りから正規化し、',' で1つずつ連結する"""
    if not raw_text:
        return ""
    parts = [p.strip() for p in re.split(r"[\r\n,、]+", str(raw_text)) if p.strip()]
    return ",".join(parts)


def get_product_stock_count(product: dict) -> int:
    """商品の現在在庫数を取得する（有限在庫用）"""
    stock_file = product.get("stock_file")
    if not stock_file:
        return 0
    try:
        with open(stock_file, "r", encoding="utf-8") as f:
            raw_content = f.read()
        formatted = format_stock_items_csv(raw_content)
        if not formatted:
            return 0
        return len(formatted.split(","))
    except FileNotFoundError:
        return 0
    except Exception:
        return 0


def get_product_max_order_display(product: dict) -> str:
    """パネル／選択メニュー表示用の最大注文数文字列を取得する"""
    configured_max = product.get("max_order")
    if product.get("infinite_stock"):
        if isinstance(configured_max, int) and configured_max > 0:
            return f"{configured_max}個"
        return "∞個"

    stock_count = get_product_stock_count(product)
    if isinstance(configured_max, int) and configured_max > 0:
        effective_max = min(stock_count, configured_max)
    else:
        effective_max = stock_count
    return f"{effective_max}個"


def get_product_effective_max_order(product: dict) -> int | None:
    """実際の注文上限数（None なら制限なし／∞）を取得する"""
    configured_max = product.get("max_order")
    if product.get("infinite_stock"):
        if isinstance(configured_max, int) and configured_max > 0:
            return configured_max
        return None

    stock_count = get_product_stock_count(product)
    if isinstance(configured_max, int) and configured_max > 0:
        return min(stock_count, configured_max)
    return stock_count


def generate_vm_order_id() -> str:
    """VM Order ID を発行する（例: VM-261129194300-A1B2C3）"""
    jst = pytz.timezone("Asia/Tokyo")
    now_str = datetime.datetime.now(jst).strftime("%y%m%d%H%M%S")
    suffix = uuid.uuid4().hex[:6].upper()
    return f"VM-{now_str}-{suffix}"


def generate_coupon_code() -> str:
    """クーポンコードを発行する（例: CP-FB1E10E844）"""
    alphabet = string.ascii_uppercase + string.digits
    suffix = "".join(random.choices(alphabet, k=10))
    return f"CP-{suffix}"


def clone_button(item: discord.ui.Button) -> discord.ui.Button:
    """既存ボタンを複製する（コールバック・custom_id・disabled はそのまま引き継ぐ）"""
    new_button = discord.ui.Button(
        style=item.style,
        label=item.label,
        emoji=item.emoji,
        custom_id=item.custom_id,
        disabled=item.disabled,
    )
    new_button.callback = item.callback
    return new_button


def clone_select(item: discord.ui.Select) -> discord.ui.Select:
    """既存セレクトを複製する（コールバック・custom_id・disabled はそのまま引き継ぐ）"""
    new_select = discord.ui.Select(
        custom_id=item.custom_id,
        placeholder=item.placeholder,
        min_values=item.min_values,
        max_values=item.max_values,
        options=list(item.options),
        disabled=item.disabled,
    )
    new_select.callback = item.callback
    return new_select


def _pack_action_rows(items) -> list:
    """ボタンは 1 行に最大 5 個、セレクトなどは 1 行に 1 個で ActionRow に詰める"""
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


def make_container_section(text: str, accessory: discord.ui.Item | None = None):
    """Components V2 の Section（左テキスト + 右アクセサリボタン等）を生成する"""
    if accessory is not None and hasattr(discord.ui, "Section"):
        return discord.ui.Section(discord.ui.TextDisplay(text), accessory=accessory)
    return None


def build_panel_layout(
    title,
    description=None,
    *,
    color=None,
    fields=None,
    view=None,
    items=None,
    footer=None,
    mention=None,
    image_url=None,
    timeout=None,
    container_blocks=None,
    outside_items=None,
    include_dev_footer=True,
):
    """
    パネルを Components V2 の Container で組み立てて LayoutView を返す。
    ※ 永続 View（bot.add_view 登録済み）を壊さないよう、items に複製アイテムを渡す運用を推奨。
    """
    head = f"# **{upper_title(str(title).strip())}**" if title else ""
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

    if view is not None:
        items = list(view.children)
        for item in items:
            view.remove_item(item)
    rows = _pack_action_rows(items or [])

    container = discord.ui.Container(accent_colour=color)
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
            container.add_item(discord.ui.TextDisplay(f"[パネル画像]({image_url})"))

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


async def edit_panel_message(message: discord.Message, layout: discord.ui.LayoutView):
    """パネルを Components V2 の内容に更新する（旧 Embed 形式のメッセージも置き換える）"""
    try:
        await message.edit(view=layout, allowed_mentions=NO_PING)
    except discord.HTTPException as e:
        if e.status != 400:
            raise
        await message.edit(content=None, embed=None, view=layout, allowed_mentions=NO_PING)


async def send_v2_response(
    interaction: discord.Interaction,
    layout: discord.ui.LayoutView,
    *,
    ephemeral: bool = True,
    allowed_mentions=NO_PING,
):
    """応答済み／未応答に関わらず Components V2 LayoutView を確実に送信する"""
    if interaction.response.is_done():
        return await interaction.followup.send(view=layout, ephemeral=ephemeral, allowed_mentions=allowed_mentions)
    return await interaction.response.send_message(view=layout, ephemeral=ephemeral, allowed_mentions=allowed_mentions)


def build_notification_role_panel_layout(
    panel_id: str,
    title: str,
    description: str,
    role_id: int,
) -> discord.ui.LayoutView:
    """通知ロールパネルを COMPONENTS V2 パネル共通ビルダー（Container 方式）で構築する"""
    accept_btn = ui.Button(
        label="通知を受け取る",
        style=discord.ButtonStyle.success,
        emoji="✅",
        custom_id=f"notif_role_add_{panel_id}",
    )
    remove_btn = ui.Button(
        label="通知解除",
        style=discord.ButtonStyle.secondary,
        emoji="✖",
        custom_id=f"notif_role_remove_{panel_id}",
    )

    body = (
        f"{description}\n\n"
        f"**付与ロール:** <@&{role_id}>\n"
        f"-# ボタンを押すとロールが付与されます / 最後の発言から5分後に再表示"
    )

    return build_panel_layout(
        title,
        body,
        color=discord.Color.blurple(),
        items=[accept_btn, remove_btn],
        footer=f"Panel ID: {panel_id}",
    )


def build_vending_panel_layout(
    vm_id: str,
    vm: dict,
    bot: commands.Bot,
    *,
    panel_title: str = None,
    panel_description: str = None,
    panel_image_url: str = None,
) -> discord.ui.LayoutView:
    """自販機パネルを Components V2 レイアウトで組み立てる"""
    is_custom = any([panel_title, panel_description, panel_image_url])
    title = panel_title if panel_title else "自販機"
    raw_desc = panel_description if panel_description else "購入したい商品を下のメニューから選択してください。"
    description = to_blockquote(raw_desc)

    products = vm.get("products", [])
    fields = []
    if products:
        for p in products:
            price_val = p.get("price", "未設定")
            if p.get("infinite_stock"):
                stock_display = "∞個"
            else:
                stock_count = get_product_stock_count(p)
                stock_display = f"{stock_count}個"

            max_order_display = get_product_max_order_display(p)
            status_text = f"### ```値段: {price_val}円 | 在庫数: {stock_display} | 最大注文数: {max_order_display}```"
            product_description = (p.get("description") or "").strip()
            if product_description:
                value = f"{to_blockquote(product_description)}\n{status_text}"
            else:
                value = status_text

            emoji_prefix = f"{p['emoji']} " if p.get("emoji") else ""
            product_title = f"## {emoji_prefix}{p.get('name', '商品名未設定')}"
            fields.append((product_title, value))
    else:
        if not is_custom:
            description = to_blockquote("現在、販売中の商品はありません。")

    panel_items = [
        clone_button(VendingMachineCog.PurchaseButton(vm_id, bot)),
        clone_button(VendingMachineCog.StockCheckButton(vm_id)),
        clone_button(VendingMachineCog.GuideButton(vm_id)),
    ]

    return build_panel_layout(
        title,
        description,
        color=discord.Color.green(),
        fields=fields if fields else None,
        items=panel_items,
        footer=f"VM ID: {vm_id}",
        image_url=panel_image_url,
    )


def register_panel_message(vm_id: str, channel_id: int, message_id: int, *, title=None, description=None, image_url=None):
    """設置・更新された自販機パネルメッセージを登録する"""
    vending_data = load_json(VENDING_DATA_FILE)
    vm = vending_data.get(vm_id)
    if not isinstance(vm, dict):
        return
    panel_messages = vm.setdefault("panel_messages", [])
    key = f"{channel_id}:{message_id}"
    filtered = [m for m in panel_messages if f"{m.get('channel_id')}:{m.get('message_id')}" != key]
    filtered.append({
        "channel_id": int(channel_id),
        "message_id": int(message_id),
        "title": title,
        "description": description,
        "image_url": image_url,
    })
    vm["panel_messages"] = filtered[-20:]
    save_json(VENDING_DATA_FILE, vending_data)


async def refresh_vending_panels(bot: commands.Bot, vm_id: str):
    """指定自販機の設置済みパネルを最新の在庫数・最大注文数に更新する"""
    if not vm_id:
        return
    vending_data = load_json(VENDING_DATA_FILE)
    vm = vending_data.get(vm_id)
    if not isinstance(vm, dict):
        return
    panel_messages = vm.get("panel_messages", [])
    if not isinstance(panel_messages, list) or not panel_messages:
        return

    valid_entries = []
    for entry in panel_messages:
        ch_id = entry.get("channel_id")
        msg_id = entry.get("message_id")
        if not ch_id or not msg_id:
            continue
        channel = bot.get_channel(int(ch_id))
        if channel is None:
            try:
                channel = await bot.fetch_channel(int(ch_id))
            except Exception:
                valid_entries.append(entry)
                continue
        try:
            message = await channel.fetch_message(int(msg_id))
            layout = build_vending_panel_layout(
                vm_id,
                vm,
                bot,
                panel_title=entry.get("title"),
                panel_description=entry.get("description"),
                panel_image_url=entry.get("image_url"),
            )
            await edit_panel_message(message, layout)
            valid_entries.append(entry)
        except discord.NotFound:
            pass
        except Exception as e:
            print(f"パネル自動更新エラー ({vm_id}/{msg_id}): {e}")
            valid_entries.append(entry)

    vending_data = load_json(VENDING_DATA_FILE)
    if vm_id in vending_data and isinstance(vending_data[vm_id], dict):
        vending_data[vm_id]["panel_messages"] = valid_entries
        save_json(VENDING_DATA_FILE, vending_data)


def load_json(file_path):
    if os.path.exists(file_path):
        with open(file_path, "r", encoding="utf-8") as f:
            try:
                return json.load(f)
            except json.JSONDecodeError:
                return {}
    return {}


def save_json(file_path, data):
    with open(file_path, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=4, ensure_ascii=False)


def load_paypay_data():
    if os.path.exists(PAYPAY_DATA_FILE):
        with open(PAYPAY_DATA_FILE, "r", encoding="utf-8") as f:
            return json.load(f)
    return {}


def save_paypay_data(data):
    with open(PAYPAY_DATA_FILE, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=4, ensure_ascii=False)


def load_stock_notification_data():
    if os.path.exists(STOCK_NOTIFICATION_DATA_FILE):
        with open(STOCK_NOTIFICATION_DATA_FILE, "r", encoding="utf-8") as f:
            try:
                data = json.load(f)
                if isinstance(data, dict):
                    data.setdefault("panels", {})
                    data.setdefault("by_vm", {})
                    return data
            except json.JSONDecodeError:
                pass
    return {"panels": {}, "by_vm": {}}


def save_stock_notification_data(data):
    with open(STOCK_NOTIFICATION_DATA_FILE, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=4, ensure_ascii=False)


def load_coupon_data():
    if os.path.exists(COUPON_DATA_FILE):
        with open(COUPON_DATA_FILE, "r", encoding="utf-8") as f:
            try:
                return json.load(f)
            except json.JSONDecodeError:
                return {}
    return {}


def save_coupon_data(data):
    with open(COUPON_DATA_FILE, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=4, ensure_ascii=False)


def load_role_assignment_data():
    if os.path.exists(ROLE_ASSIGNMENT_DATA_FILE):
        with open(ROLE_ASSIGNMENT_DATA_FILE, "r", encoding="utf-8") as f:
            try:
                return json.load(f)
            except json.JSONDecodeError:
                return {}
    return {}


def save_role_assignment_data(data):
    with open(ROLE_ASSIGNMENT_DATA_FILE, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=4, ensure_ascii=False)


# =========================================================
# 売上割合振り分け（PayPay受け取り設定）ヘルパー
# =========================================================

PAYOUT_ROLE_LABELS = {
    "main": "メイン",
    "sub": "サブ",
    "backup": "予備",
}
PAYOUT_ROLE_PRIORITY = {
    "main": 0,
    "sub": 1,
    "backup": 2,
}
MAX_PAYOUT_ACCOUNTS = 5


def mask_phone_number(phone: str) -> str:
    """電話番号を 070******56 形式でマスクする"""
    phone = str(phone or "不明")
    if len(phone) >= 5:
        return f"{phone[:3]}{'*' * (len(phone) - 5)}{phone[-2:]}"
    if len(phone) > 2:
        return f"{phone[:1]}{'*' * (len(phone) - 2)}{phone[-1:]}"
    return phone


def parse_payout_role(raw_role: str) -> str | None:
    """入力された種別文字列を 'main' / 'sub' / 'backup' に正規化する"""
    val = (raw_role or "").strip().lower()
    if val in ("メイン", "main", "1"):
        return "main"
    if val in ("サブ", "sub", "2"):
        return "sub"
    if val in ("予備", "backup", "3"):
        return "backup"
    return None


def parse_min_amount(raw_amount: str) -> int | None:
    """条件金額入力文字列を整数（>= 0）へ変換する"""
    cleaned = re.sub(r"[,、円以上\s]", "", str(raw_amount or ""))
    if not cleaned:
        return 0
    try:
        val = int(cleaned)
        return val if val >= 0 else None
    except ValueError:
        return None


async def get_server_paypay_accounts(guild: discord.Guild | None) -> dict[str, dict]:
    """指定サーバーに所属しているメンバーの PayPay アカウントのみ取得する"""
    if guild is None:
        return {}
    paypay_data = load_paypay_data()
    guild_member_ids = {str(m.id) for m in guild.members}
    server_accounts: dict[str, dict] = {}
    for uid, creds in paypay_data.items():
        if not isinstance(creds, dict):
            continue
        uid_str = str(uid)
        if uid_str in guild_member_ids:
            server_accounts[uid_str] = creds
            continue
        try:
            member = await guild.fetch_member(int(uid_str))
            if member is not None:
                server_accounts[uid_str] = creds
        except Exception:
            pass
    return server_accounts


def sort_payout_accounts(accounts: list[dict]) -> list[dict]:
    """受け取りアカウントを メイン → サブ → 予備 の順に並べる"""
    return sorted(
        accounts,
        key=lambda a: PAYOUT_ROLE_PRIORITY.get(a.get("role_type", "sub"), 1),
    )


def recalculate_auto_ratios(payout_settings: dict) -> None:
    """おまかせモード時に非予備アカウントへ均等に割合を配分する"""
    accounts = payout_settings.get("accounts", [])
    active_indices = [i for i, a in enumerate(accounts) if a.get("role_type") != "backup"]
    for a in accounts:
        if a.get("role_type") == "backup":
            a["percentage"] = 0
    if not active_indices:
        return
    base = 100 // len(active_indices)
    rem = 100 % len(active_indices)
    for offset, idx in enumerate(active_indices):
        accounts[idx]["percentage"] = base + (1 if offset < rem else 0)


def sync_primary_paypay_id(vm: dict, payout_settings: dict) -> None:
    """従来の vm['paypay_id'] をメインアカウントと同期する"""
    accounts = payout_settings.get("accounts", [])
    main_acc = next((a for a in accounts if a.get("role_type") == "main"), None)
    if main_acc:
        vm["paypay_id"] = main_acc.get("paypay_user_id")
        return
    non_backup = next((a for a in accounts if a.get("role_type") != "backup"), None)
    if non_backup:
        vm["paypay_id"] = non_backup.get("paypay_user_id")
        return
    vm["paypay_id"] = accounts[0].get("paypay_user_id") if accounts else None


def ensure_payout_settings(vm: dict, server_paypay: dict[str, dict], guild_id: int | None = None) -> dict:
    """自販機の payout_settings を初期化・正規化して返す"""
    ps = vm.get("payout_settings")
    if not isinstance(ps, dict):
        accounts = []
        legacy_uid = str(vm.get("paypay_id") or "")
        if legacy_uid and legacy_uid in server_paypay:
            accounts.append({
                "paypay_user_id": legacy_uid,
                "role_type": "main",
                "percentage": 100,
                "min_amount": 0,
            })
        ps = {
            "guild_id": guild_id,
            "ratio_mode": "manual",
            "auto_switch": True,
            "rr_weights": {},
            "accounts": accounts,
        }
        vm["payout_settings"] = ps
    else:
        if guild_id is not None:
            ps["guild_id"] = guild_id
        ps.setdefault("ratio_mode", "manual")
        ps.setdefault("auto_switch", True)
        ps.setdefault("rr_weights", {})
        ps.setdefault("accounts", [])
        ps["accounts"] = sort_payout_accounts(ps["accounts"])
    return ps


def select_payout_candidates(
    vm: dict,
    final_price: int,
    server_paypay: dict[str, dict],
) -> tuple[list[dict], dict[str, int]]:
    """購入金額・割合・条件金額・自動切り替え設定に応じて決済を試行する候補を返す"""
    ps = vm.get("payout_settings")
    if not isinstance(ps, dict) or not ps.get("accounts"):
        legacy_uid = str(vm.get("paypay_id") or "")
        if legacy_uid and legacy_uid in server_paypay:
            return [{"paypay_user_id": legacy_uid, "role_type": "main", "percentage": 100, "min_amount": 0}], {}
        return [], {}

    accounts = ps.get("accounts", [])
    auto_switch = bool(ps.get("auto_switch", True))
    ratio_mode = ps.get("ratio_mode", "manual")
    rr_weights = {str(k): int(v) for k, v in (ps.get("rr_weights") or {}).items()}

    valid_accounts = [
        acc for acc in accounts
        if str(acc.get("paypay_user_id", "")) in server_paypay
    ]
    if not valid_accounts:
        return [], rr_weights

    non_backup = [a for a in valid_accounts if a.get("role_type") != "backup"]
    backup_accounts = [a for a in valid_accounts if a.get("role_type") == "backup"]

    eligible = [
        a for a in non_backup
        if int(a.get("percentage", 0) or 0) > 0 and final_price >= int(a.get("min_amount", 0) or 0)
    ]

    if not eligible:
        eligible = [
            a for a in non_backup
            if int(a.get("percentage", 0) or 0) > 0 and int(a.get("min_amount", 0) or 0) == 0
        ]

    if not eligible:
        eligible = [a for a in non_backup if final_price >= int(a.get("min_amount", 0) or 0)] or non_backup

    if not eligible:
        return (backup_accounts if auto_switch else []), rr_weights

    weights_map: dict[str, int] = {}
    if ratio_mode == "auto":
        for a in eligible:
            weights_map[str(a["paypay_user_id"])] = 1
    else:
        for a in eligible:
            pct = int(a.get("percentage", 0) or 0)
            weights_map[str(a["paypay_user_id"])] = max(1, pct)

    total_weight = sum(weights_map.values())
    selected = None
    best_current = None
    for a in eligible:
        uid = str(a["paypay_user_id"])
        cur = rr_weights.get(uid, 0) + weights_map[uid]
        rr_weights[uid] = cur
        if best_current is None or cur > best_current:
            best_current = cur
            selected = a

    if selected is not None:
        sel_uid = str(selected["paypay_user_id"])
        rr_weights[sel_uid] = rr_weights.get(sel_uid, 0) - total_weight

    if not auto_switch:
        return ([selected] if selected else []), rr_weights

    ordered: list[dict] = []
    seen_uids: set[str] = set()
    for group in (
        [selected] if selected else [],
        sorted(eligible, key=lambda a: int(a.get("percentage", 0) or 0), reverse=True),
        non_backup,
        backup_accounts,
    ):
        for a in group:
            uid = str(a.get("paypay_user_id", ""))
            if uid and uid not in seen_uids:
                seen_uids.add(uid)
                ordered.append(a)

    return ordered, rr_weights


def _format_member_option_label(guild: discord.Guild | None, uid: str, creds: dict) -> tuple[str, str]:
    """セレクトメニュー用の (label, description) を生成する"""
    masked = mask_phone_number(creds.get("phone", "不明"))
    member = guild.get_member(int(uid)) if guild else None
    if member:
        label = f"{member.display_name} ({masked})"
        desc = f"@{member.name} / ID: {uid}"
    else:
        label = f"ユーザー ({masked})"
        desc = f"ID: {uid}"
    return label[:100], desc[:100]


def build_payout_settings_layout(
    vm_id: str,
    vm: dict,
    guild: discord.Guild,
    server_paypay: dict[str, dict],
    owner_user_id: str,
    bot: commands.Bot,
) -> discord.ui.LayoutView:
    """受け取り設定パネルを COMPONENTS V2 パネル共通ビルダー（Container 方式）で構築する"""
    ps = ensure_payout_settings(vm, server_paypay, guild.id if guild else None)
    accounts = ps.get("accounts", [])
    ratio_mode = ps.get("ratio_mode", "manual")
    auto_switch = bool(ps.get("auto_switch", True))

    container_blocks: list = [discord.ui.Separator()]

    if accounts:
        for idx, acc in enumerate(accounts):
            uid = str(acc.get("paypay_user_id", ""))
            creds = server_paypay.get(uid)
            role_type = acc.get("role_type", "sub")
            role_label = PAYOUT_ROLE_LABELS.get(role_type, "サブ")
            pct = int(acc.get("percentage", 0) or 0)
            min_amount = int(acc.get("min_amount", 0) or 0)

            if creds:
                masked_phone = mask_phone_number(creds.get("phone", "不明"))
            else:
                all_paypay = load_paypay_data()
                raw_creds = all_paypay.get(uid, {})
                masked_phone = mask_phone_number(raw_creds.get("phone", "不明"))

            sub_parts = [masked_phone]
            if min_amount > 0:
                sub_parts.append(f"{min_amount:,}円以上")
            if role_type == "backup":
                sub_parts.append("予備")
            if not creds:
                sub_parts.append("サーバー外または未登録")

            row_text = f"**{role_label}** {pct}%\n-# {'・'.join(sub_parts)}"

            edit_btn = ui.Button(
                label="編集",
                style=discord.ButtonStyle.secondary,
                custom_id=f"payout_edit_{vm_id}_{idx}",
            )

            async def _on_edit_click(inter: discord.Interaction, account_index: int = idx):
                if str(inter.user.id) != str(owner_user_id):
                    return await inter.response.send_message("このパネルは操作できません。", ephemeral=True)
                fresh_server_paypay = await get_server_paypay_accounts(inter.guild)
                vending_data = load_json(VENDING_DATA_FILE)
                fresh_vm = vending_data.get(vm_id)
                if not fresh_vm or fresh_vm.get("owner_id") != str(owner_user_id):
                    return await inter.response.send_message("自販機が見つかりません。", ephemeral=True)
                edit_layout = build_payout_account_edit_layout(
                    vm_id, fresh_vm, account_index, inter.guild, fresh_server_paypay, owner_user_id, bot
                )
                await inter.response.edit_message(view=edit_layout)

            edit_btn.callback = _on_edit_click

            sec = make_container_section(row_text, accessory=edit_btn)
            if sec is not None:
                container_blocks.append(sec)
            else:
                container_blocks.append(discord.ui.TextDisplay(row_text))
                container_blocks.extend(_pack_action_rows([edit_btn]))
    else:
        container_blocks.append(
            discord.ui.TextDisplay(
                "-# 登録されている受け取り用PayPayアカウントがありません。\n"
                "-# 下の「アカウントを追加」ボタンからこのサーバーのPayPayアカウントを追加してください。"
            )
        )

    non_backup_accounts = [a for a in accounts if a.get("role_type") != "backup"]
    if non_backup_accounts and ratio_mode == "manual":
        active_sum = sum(int(a.get("percentage", 0) or 0) for a in non_backup_accounts)
        if active_sum != 100:
            container_blocks.append(
                discord.ui.TextDisplay(f"-# ⚠️ 現在の合計割合は {active_sum}% です（100% に調整してください）")
            )

    container_blocks.append(discord.ui.Separator())

    ratio_mode_label = "指定" if ratio_mode == "manual" else "おまかせ"
    container_blocks.append(discord.ui.TextDisplay(f"**割合** {ratio_mode_label}"))

    change_ratio_btn = ui.Button(
        label="割合を変更",
        style=discord.ButtonStyle.secondary,
        custom_id=f"payout_ratio_edit_{vm_id}",
        disabled=(len(non_backup_accounts) == 0),
    )

    async def _on_change_ratio(inter: discord.Interaction):
        if str(inter.user.id) != str(owner_user_id):
            return await inter.response.send_message("このパネルは操作できません。", ephemeral=True)
        fresh_server_paypay = await get_server_paypay_accounts(inter.guild)
        vending_data = load_json(VENDING_DATA_FILE)
        fresh_vm = vending_data.get(vm_id)
        if not fresh_vm or fresh_vm.get("owner_id") != str(owner_user_id):
            return await inter.response.send_message("自販機が見つかりません。", ephemeral=True)
        fresh_ps = ensure_payout_settings(fresh_vm, fresh_server_paypay, inter.guild.id if inter.guild else None)
        target_accounts = [a for a in fresh_ps.get("accounts", []) if a.get("role_type") != "backup"]
        if not target_accounts:
            return await inter.response.send_message("割合を設定できるアカウント（メインまたはサブ）がありません。", ephemeral=True)
        modal = VendingMachineCog.PayoutRatioModal(vm_id, target_accounts, fresh_server_paypay, owner_user_id, bot)
        await inter.response.send_modal(modal)

    change_ratio_btn.callback = _on_change_ratio

    toggle_mode_btn = ui.Button(
        label="おまかせにする" if ratio_mode == "manual" else "指定にする",
        style=discord.ButtonStyle.secondary,
        custom_id=f"payout_ratio_mode_{vm_id}",
    )

    async def _on_toggle_ratio_mode(inter: discord.Interaction):
        if str(inter.user.id) != str(owner_user_id):
            return await inter.response.send_message("このパネルは操作できません。", ephemeral=True)
        fresh_server_paypay = await get_server_paypay_accounts(inter.guild)
        vending_data = load_json(VENDING_DATA_FILE)
        fresh_vm = vending_data.get(vm_id)
        if not fresh_vm or fresh_vm.get("owner_id") != str(owner_user_id):
            return await inter.response.send_message("自販機が見つかりません。", ephemeral=True)
        fresh_ps = ensure_payout_settings(fresh_vm, fresh_server_paypay, inter.guild.id if inter.guild else None)
        new_mode = "auto" if fresh_ps.get("ratio_mode", "manual") == "manual" else "manual"
        fresh_ps["ratio_mode"] = new_mode
        if new_mode == "auto":
            recalculate_auto_ratios(fresh_ps)
        sync_primary_paypay_id(fresh_vm, fresh_ps)
        save_json(VENDING_DATA_FILE, vending_data)
        updated_layout = build_payout_settings_layout(
            vm_id, fresh_vm, inter.guild, fresh_server_paypay, owner_user_id, bot
        )
        await inter.response.edit_message(view=updated_layout)

    toggle_mode_btn.callback = _on_toggle_ratio_mode

    container_blocks.extend(_pack_action_rows([change_ratio_btn, toggle_mode_btn]))

    auto_status_label = "オン" if auto_switch else "オフ"
    auto_toggle_btn = ui.Button(
        label="オフにする" if auto_switch else "オンにする",
        style=discord.ButtonStyle.secondary,
        custom_id=f"payout_auto_switch_{vm_id}",
    )

    async def _on_toggle_auto_switch(inter: discord.Interaction):
        if str(inter.user.id) != str(owner_user_id):
            return await inter.response.send_message("このパネルは操作できません。", ephemeral=True)
        fresh_server_paypay = await get_server_paypay_accounts(inter.guild)
        vending_data = load_json(VENDING_DATA_FILE)
        fresh_vm = vending_data.get(vm_id)
        if not fresh_vm or fresh_vm.get("owner_id") != str(owner_user_id):
            return await inter.response.send_message("自販機が見つかりません。", ephemeral=True)
        fresh_ps = ensure_payout_settings(fresh_vm, fresh_server_paypay, inter.guild.id if inter.guild else None)
        fresh_ps["auto_switch"] = not bool(fresh_ps.get("auto_switch", True))
        save_json(VENDING_DATA_FILE, vending_data)
        updated_layout = build_payout_settings_layout(
            vm_id, fresh_vm, inter.guild, fresh_server_paypay, owner_user_id, bot
        )
        await inter.response.edit_message(view=updated_layout)

    auto_toggle_btn.callback = _on_toggle_auto_switch

    auto_sec = make_container_section(
        f"**アカウント自動切り替え** {auto_status_label}",
        accessory=auto_toggle_btn,
    )
    if auto_sec is not None:
        container_blocks.append(auto_sec)
    else:
        container_blocks.append(discord.ui.TextDisplay(f"**アカウント自動切り替え** {auto_status_label}"))
        container_blocks.extend(_pack_action_rows([auto_toggle_btn]))

    add_account_btn = ui.Button(
        label="アカウントを追加",
        style=discord.ButtonStyle.success,
        custom_id=f"payout_add_acc_{vm_id}",
    )

    async def _on_add_account(inter: discord.Interaction):
        if str(inter.user.id) != str(owner_user_id):
            return await inter.response.send_message("このパネルは操作できません。", ephemeral=True)
        if not inter.guild:
            return await inter.response.send_message("サーバー内で実行してください。", ephemeral=True)
        fresh_server_paypay = await get_server_paypay_accounts(inter.guild)
        vending_data = load_json(VENDING_DATA_FILE)
        fresh_vm = vending_data.get(vm_id)
        if not fresh_vm or fresh_vm.get("owner_id") != str(owner_user_id):
            return await inter.response.send_message("自販機が見つかりません。", ephemeral=True)
        fresh_ps = ensure_payout_settings(fresh_vm, fresh_server_paypay, inter.guild.id)
        current_accounts = fresh_ps.get("accounts", [])
        if len(current_accounts) >= MAX_PAYOUT_ACCOUNTS:
            return await inter.response.send_message(
                f"受け取りアカウントは最大{MAX_PAYOUT_ACCOUNTS}件まで追加できます。",
                ephemeral=True,
            )

        existing_uids = {str(a.get("paypay_user_id")) for a in current_accounts}
        available = {
            uid: creds for uid, creds in fresh_server_paypay.items()
            if uid not in existing_uids
        }
        if not available:
            return await inter.response.send_message(
                "このサーバーで追加可能なPayPayアカウントがありません。\n"
                "サーバーメンバーが `/paypay登録` で登録すると選択できるようになります。",
                ephemeral=True,
            )

        add_layout = build_payout_add_account_layout(
            vm_id, fresh_vm, inter.guild, available, owner_user_id, bot
        )
        await inter.response.edit_message(view=add_layout)

    add_account_btn.callback = _on_add_account

    return build_panel_layout(
        "受け取り設定",
        vm.get("name", "名称未設定"),
        color=discord.Color.blurple(),
        container_blocks=container_blocks,
        outside_items=[add_account_btn],
        include_dev_footer=False,
        timeout=900,
    )


def build_payout_add_account_layout(
    vm_id: str,
    vm: dict,
    guild: discord.Guild,
    available_paypay: dict[str, dict],
    owner_user_id: str,
    bot: commands.Bot,
) -> discord.ui.LayoutView:
    """このサーバーに登録されているPayPayアカウントを選択して追加する画面（Container方式）"""
    options = []
    for uid, creds in list(available_paypay.items())[:25]:
        label, desc = _format_member_option_label(guild, uid, creds)
        options.append(discord.SelectOption(label=label, value=uid, description=desc))

    select = ui.Select(
        placeholder="追加するPayPayアカウントを選択（このサーバー限定）",
        options=options,
        custom_id=f"payout_add_select_{vm_id}",
    )

    async def _on_select_add(inter: discord.Interaction):
        if str(inter.user.id) != str(owner_user_id):
            return await inter.response.send_message("このパネルは操作できません。", ephemeral=True)
        selected_uid = select.values[0]
        fresh_server_paypay = await get_server_paypay_accounts(inter.guild)
        if selected_uid not in fresh_server_paypay:
            return await inter.response.send_message(
                "選択されたPayPayアカウントはこのサーバーに登録されていません。",
                ephemeral=True,
            )
        vending_data = load_json(VENDING_DATA_FILE)
        fresh_vm = vending_data.get(vm_id, {})
        existing_accounts = (fresh_vm.get("payout_settings") or {}).get("accounts", [])
        has_main = any(a.get("role_type") == "main" for a in existing_accounts)
        masked = mask_phone_number(fresh_server_paypay[selected_uid].get("phone", "不明"))
        modal = VendingMachineCog.AddPayoutAccountModal(
            vm_id, selected_uid, masked, has_main, owner_user_id, bot
        )
        await inter.response.send_modal(modal)

    select.callback = _on_select_add

    back_btn = ui.Button(
        label="戻る",
        style=discord.ButtonStyle.secondary,
        custom_id=f"payout_add_back_{vm_id}",
    )

    async def _on_back(inter: discord.Interaction):
        if str(inter.user.id) != str(owner_user_id):
            return await inter.response.send_message("このパネルは操作できません。", ephemeral=True)
        fresh_server_paypay = await get_server_paypay_accounts(inter.guild)
        vending_data = load_json(VENDING_DATA_FILE)
        fresh_vm = vending_data.get(vm_id)
        if not fresh_vm:
            return await inter.response.send_message("自販機が見つかりません。", ephemeral=True)
        layout = build_payout_settings_layout(
            vm_id, fresh_vm, inter.guild, fresh_server_paypay, owner_user_id, bot
        )
        await inter.response.edit_message(view=layout)

    back_btn.callback = _on_back

    return build_panel_layout(
        "アカウントを追加",
        f"**{vm.get('name', '名称未設定')}**\nこのサーバーに登録されているPayPayアカウントから追加するアカウントを選択してください。",
        color=discord.Color.blurple(),
        items=[select, back_btn],
        include_dev_footer=False,
        timeout=900,
    )


def build_payout_account_edit_layout(
    vm_id: str,
    vm: dict,
    account_index: int,
    guild: discord.Guild,
    server_paypay: dict[str, dict],
    owner_user_id: str,
    bot: commands.Bot,
) -> discord.ui.LayoutView:
    """個別アカウント編集画面（Container方式）"""
    ps = ensure_payout_settings(vm, server_paypay, guild.id if guild else None)
    accounts = ps.get("accounts", [])
    if account_index < 0 or account_index >= len(accounts):
        return build_payout_settings_layout(vm_id, vm, guild, server_paypay, owner_user_id, bot)

    acc = accounts[account_index]
    uid = str(acc.get("paypay_user_id", ""))
    role_type = acc.get("role_type", "sub")
    role_label = PAYOUT_ROLE_LABELS.get(role_type, "サブ")
    pct = int(acc.get("percentage", 0) or 0)
    min_amount = int(acc.get("min_amount", 0) or 0)

    creds = server_paypay.get(uid) or load_paypay_data().get(uid, {})
    masked_phone = mask_phone_number(creds.get("phone", "不明"))
    cond_text = f"{min_amount:,}円以上" if min_amount > 0 else "条件なし"
    server_status = "利用可能（サーバー内）" if uid in server_paypay else "⚠️ サーバー外または未登録"

    edit_detail_btn = ui.Button(
        label="種別・割合・条件を編集",
        style=discord.ButtonStyle.primary,
        custom_id=f"payout_edit_detail_{vm_id}_{account_index}",
    )

    async def _on_edit_detail(inter: discord.Interaction):
        if str(inter.user.id) != str(owner_user_id):
            return await inter.response.send_message("このパネルは操作できません。", ephemeral=True)
        modal = VendingMachineCog.EditPayoutAccountModal(vm_id, account_index, acc, owner_user_id, bot)
        await inter.response.send_modal(modal)

    edit_detail_btn.callback = _on_edit_detail

    delete_btn = ui.Button(
        label="削除する",
        style=discord.ButtonStyle.danger,
        custom_id=f"payout_edit_delete_{vm_id}_{account_index}",
    )

    async def _on_delete(inter: discord.Interaction):
        if str(inter.user.id) != str(owner_user_id):
            return await inter.response.send_message("このパネルは操作できません。", ephemeral=True)
        fresh_server_paypay = await get_server_paypay_accounts(inter.guild)
        vending_data = load_json(VENDING_DATA_FILE)
        fresh_vm = vending_data.get(vm_id)
        if not fresh_vm or fresh_vm.get("owner_id") != str(owner_user_id):
            return await inter.response.send_message("自販機が見つかりません。", ephemeral=True)
        fresh_ps = ensure_payout_settings(fresh_vm, fresh_server_paypay, inter.guild.id if inter.guild else None)
        accs = fresh_ps.get("accounts", [])
        if 0 <= account_index < len(accs):
            accs.pop(account_index)
        if fresh_ps.get("ratio_mode") == "auto":
            recalculate_auto_ratios(fresh_ps)
        sync_primary_paypay_id(fresh_vm, fresh_ps)
        save_json(VENDING_DATA_FILE, vending_data)
        layout = build_payout_settings_layout(
            vm_id, fresh_vm, inter.guild, fresh_server_paypay, owner_user_id, bot
        )
        await inter.response.edit_message(view=layout)

    delete_btn.callback = _on_delete

    back_btn = ui.Button(
        label="戻る",
        style=discord.ButtonStyle.secondary,
        custom_id=f"payout_edit_back_{vm_id}_{account_index}",
    )

    async def _on_back(inter: discord.Interaction):
        if str(inter.user.id) != str(owner_user_id):
            return await inter.response.send_message("このパネルは操作できません。", ephemeral=True)
        fresh_server_paypay = await get_server_paypay_accounts(inter.guild)
        vending_data = load_json(VENDING_DATA_FILE)
        fresh_vm = vending_data.get(vm_id)
        if not fresh_vm:
            return await inter.response.send_message("自販機が見つかりません。", ephemeral=True)
        layout = build_payout_settings_layout(
            vm_id, fresh_vm, inter.guild, fresh_server_paypay, owner_user_id, bot
        )
        await inter.response.edit_message(view=layout)

    back_btn.callback = _on_back

    items_list: list = [edit_detail_btn, delete_btn, back_btn]

    other_uids = {str(a.get("paypay_user_id")) for idx_a, a in enumerate(accounts) if idx_a != account_index}
    swap_candidates = {
        c_uid: c_creds for c_uid, c_creds in server_paypay.items()
        if c_uid not in other_uids
    }
    if swap_candidates:
        swap_options = []
        for c_uid, c_creds in list(swap_candidates.items())[:25]:
            label, desc = _format_member_option_label(guild, c_uid, c_creds)
            swap_options.append(discord.SelectOption(
                label=label, value=c_uid, description=desc, default=(c_uid == uid)
            ))
        swap_select = ui.Select(
            placeholder="PayPayアカウントを変更（このサーバー限定）",
            options=swap_options,
            custom_id=f"payout_swap_select_{vm_id}_{account_index}",
        )

        async def _on_swap(inter: discord.Interaction):
            if str(inter.user.id) != str(owner_user_id):
                return await inter.response.send_message("このパネルは操作できません。", ephemeral=True)
            new_uid = swap_select.values[0]
            fresh_server_paypay = await get_server_paypay_accounts(inter.guild)
            if new_uid not in fresh_server_paypay:
                return await inter.response.send_message(
                    "このサーバーに登録されていないPayPayアカウントは選択できません。",
                    ephemeral=True,
                )
            vending_data = load_json(VENDING_DATA_FILE)
            fresh_vm = vending_data.get(vm_id)
            if not fresh_vm or fresh_vm.get("owner_id") != str(owner_user_id):
                return await inter.response.send_message("自販機が見つかりません。", ephemeral=True)
            fresh_ps = ensure_payout_settings(fresh_vm, fresh_server_paypay, inter.guild.id if inter.guild else None)
            accs = fresh_ps.get("accounts", [])
            if 0 <= account_index < len(accs):
                accs[account_index]["paypay_user_id"] = new_uid
            sync_primary_paypay_id(fresh_vm, fresh_ps)
            save_json(VENDING_DATA_FILE, vending_data)
            layout = build_payout_settings_layout(
                vm_id, fresh_vm, inter.guild, fresh_server_paypay, owner_user_id, bot
            )
            await inter.response.edit_message(view=layout)

        swap_select.callback = _on_swap
        items_list.insert(0, swap_select)

    return build_panel_layout(
        "アカウント設定編集",
        f"**{vm.get('name', '名称未設定')}**",
        color=discord.Color.blurple(),
        fields=[
            ("種別 / 割合", f"```{role_label} / {pct}%```"),
            ("電話番号 / 状態", f"```{masked_phone} ({server_status})```"),
            ("金額条件", f"```{cond_text}```"),
        ],
        items=items_list,
        include_dev_footer=False,
        timeout=900,
    )


async def vending_machine_autocomplete(interaction: discord.Interaction, current: str) -> list[app_commands.Choice[str]]:
    vending_data = load_json(VENDING_DATA_FILE)
    user_id_str = str(interaction.user.id)

    user_machines = [
        (vm_id, vm_data) for vm_id, vm_data in vending_data.items()
        if isinstance(vm_data, dict) and vm_data.get("owner_id") == user_id_str
    ]

    return [
        app_commands.Choice(name=vm_data.get("name", "名称未設定"), value=vm_id)
        for vm_id, vm_data in user_machines
        if current.lower() in vm_data.get("name", "").lower()
    ][:25]


async def notification_panel_autocomplete(interaction: discord.Interaction, current: str) -> list[app_commands.Choice[str]]:
    notif_data = load_stock_notification_data()
    panels = notif_data.get("panels", {})
    guild_id = interaction.guild.id if interaction.guild else None
    user_id_str = str(interaction.user.id)

    choices = []
    for panel_id, info in panels.items():
        if not isinstance(info, dict):
            continue
        if guild_id and info.get("guild_id") != guild_id:
            continue
        if info.get("owner_id") != user_id_str:
            continue
        title = info.get("title", "通知パネル")
        label = f"{title} ({panel_id[:8]})"
        if current.lower() in label.lower():
            choices.append(app_commands.Choice(name=label[:100], value=panel_id))
    return choices[:25]


async def coupon_autocomplete(interaction: discord.Interaction, current: str) -> list[app_commands.Choice[str]]:
    coupon_data = load_coupon_data()
    user_id_str = str(interaction.user.id)
    vending_data = load_json(VENDING_DATA_FILE)

    choices = []
    for coupon_code, coupon_info in coupon_data.items():
        if coupon_info.get("owner_id") != user_id_str:
            continue
        if current.lower() in coupon_code.lower():
            discount = coupon_info.get("discount", 0)
            vending_machine_id = coupon_info.get("vending_machine_id", "")
            vm_name = vending_data.get(vending_machine_id, {}).get("name", "不明")
            choices.append(app_commands.Choice(
                name=f"{coupon_code} (-{discount}円) [{vm_name}]"[:100],
                value=coupon_code
            ))

    return choices[:25]


async def handle_error(interaction: discord.Interaction, error: Exception, ephemeral: bool = True):
    try:
        layout = build_panel_layout(
            "エラーが発生しました",
            f"```{str(error)}```",
            color=discord.Color.red(),
            footer=PANEL_DEV_TEXT,
        )
        await send_v2_response(interaction, layout, ephemeral=ephemeral)
    except Exception as e:
        print(f"Error sending error message: {error} / {e}")


def extract_paypay_link(text: str) -> str | None:
    if not text:
        return None
    match = re.search(r"https?://pay\.paypay\.ne\.jp/[A-Za-z0-9_\-]+", text)
    return match.group(0) if match else None


def find_order_by_id(vm_order_id: str) -> tuple[str | None, dict | None, dict | None]:
    """VM Order ID から (vending_machine_id, vm_data, order_data) を検索する"""
    target_id = (vm_order_id or "").strip()
    if not target_id:
        return None, None, None
    vending_data = load_json(VENDING_DATA_FILE)
    for vm_id, vm_data in vending_data.items():
        if not isinstance(vm_data, dict):
            continue
        orders = vm_data.get("orders", {})
        if isinstance(orders, dict) and target_id in orders:
            return vm_id, vm_data, orders[target_id]
    return None, None, None


async def check_sales(interaction: discord.Interaction, products: list):
    """各商品の販売数を埋め込み（Container）内で分かりやすく表示する"""
    if not products:
        layout = build_panel_layout(
            "販売数確認",
            "この自販機には商品が登録されていません。",
            color=discord.Color.blue(),
            footer=PANEL_DEV_TEXT,
        )
        await send_v2_response(interaction, layout, ephemeral=True)
        return

    lines = []
    total_sales = 0
    for idx, product in enumerate(products, start=1):
        product_name = product.get("name", "不明")
        sales_count = int(product.get("sales_count", 0) or 0)
        total_sales += sales_count
        emoji_prefix = f"{product['emoji']} " if product.get("emoji") else ""
        lines.append(f"**{idx}. {emoji_prefix}{product_name}**\n```販売数: {sales_count:,}個```")

    layout = build_panel_layout(
        "販売数確認",
        "この自販機の商品ごとの販売数一覧です。",
        color=discord.Color.blue(),
        fields=[
            ("商品別 販売数", "\n\n".join(lines)),
            ("合計販売数", f"### ```{total_sales:,}個```"),
        ],
        footer=PANEL_DEV_TEXT,
    )
    await send_v2_response(interaction, layout, ephemeral=True)


def build_guide_detail_layout(
    vm_id: str,
    vm_name: str,
    product: dict,
    page_index: int = 0,
) -> discord.ui.LayoutView:
    """選択した商品の使い方・規約を表示のみの Container で構築する"""
    guide_text = (product.get("guide_terms") or "").strip()
    if not guide_text:
        guide_text = "使い方・規約は登録されていません。"

    emoji_prefix = f"{product['emoji']} " if product.get("emoji") else ""
    product_title = f"{emoji_prefix}{product.get('name', '商品名未設定')}"

    return build_panel_layout(
        f"使い方・規約 - {product_title}",
        guide_text,
        color=discord.Color.blurple(),
        footer=f"{vm_name} | {PANEL_DEV_TEXT}",
    )


class VendingMachineCog(commands.Cog):
    def __init__(self, bot):
        self.bot = bot

    @app_commands.command(
        name="購入後実績チャンネル",
        description="購入後に実績を記入してもらうチャンネルを指定します",
    )
    @app_commands.describe(channel="実績記入パネルが設置されているチャンネル")
    async def set_purchase_vouch_channel(
        self,
        interaction: discord.Interaction,
        channel: discord.TextChannel,
    ):
        if not interaction.guild:
            await interaction.response.send_message(
                "サーバー内で実行してください。", ephemeral=True
            )
            return
        settings = load_purchase_vouch_channels()
        settings[str(interaction.guild.id)] = channel.id
        save_purchase_vouch_channels(settings)
        await interaction.response.send_message(
            f"購入後の実績記入チャンネルを {channel.mention} に設定しました。\n"
            "今後の購入では、実績投稿が完了してから商品をDMでお届けします。",
            ephemeral=True,
        )

    @app_commands.command(
        name="購入実績確認",
        description="Order IDから実績投稿・商品配達の状態を確認します",
    )
    @app_commands.describe(order_id="確認したいVM Order ID")
    async def check_purchase_vouch_status(
        self,
        interaction: discord.Interaction,
        order_id: str,
    ):
        if not interaction.guild or not interaction.user.guild_permissions.manage_guild:
            await interaction.response.send_message(
                "このコマンドはサーバー管理権限を持つユーザーのみ使用できます。",
                ephemeral=True,
            )
            return

        target = re.sub(r"[^A-Za-z0-9]", "", order_id or "").upper()
        vending_data = load_json(VENDING_DATA_FILE)
        matched = None
        for vm_data in vending_data.values():
            if not isinstance(vm_data, dict):
                continue
            for key, order in (vm_data.get("orders") or {}).items():
                if not isinstance(order, dict):
                    continue
                oid = order.get("vm_order_id") or order.get("order_id") or key
                normalized = re.sub(r"[^A-Za-z0-9]", "", str(oid)).upper()
                if normalized == target:
                    matched = order
                    break
            if matched:
                break

        if not matched:
            await interaction.response.send_message(
                "指定されたOrder IDの注文が見つかりません。", ephemeral=True
            )
            return

        vouch_status = "✅ 投稿済み" if matched.get("vouch_submitted") else "⏳ 未投稿"
        delivery_statuses = {
            "awaiting_vouch": "⏳ 実績待ち（未配達）",
            "delivering": "🟡 配達処理中",
            "delivered": "✅ 配達済み",
            "delivery_failed": "⚠️ DM送信失敗",
            "vouch_channel_unavailable": "⚠️ 実績チャンネル未取得",
        }
        delivery_status = delivery_statuses.get(
            str(matched.get("delivery_status") or ""),
            str(matched.get("delivery_status") or "状態不明"),
        )
        status_layout = build_panel_layout(
            "購入実績の確認",
            None,
            color=discord.Color.gold(),
            fields=[
                ("Order ID", f"`{order_id}`"),
                ("購入者", f"<@{matched.get('user_id', '0')}>"),
                ("商品", f"{matched.get('product_name', '不明')} × {matched.get('quantity', 1)}"),
                ("実績投稿", vouch_status),
                ("商品配達", delivery_status),
                ("実績メッセージID", str(matched.get("vouch_message_id") or "未記録")),
                ("配達日時", str(matched.get("delivered_at") or "未配達")),
            ],
            footer=PANEL_DEV_TEXT,
        )
        await send_v2_response(interaction, status_layout, ephemeral=True)

    async def cog_load(self):
        vending_data = load_json(VENDING_DATA_FILE)

        for vm_id in vending_data.keys():
            view = VendingMachineCog.VendingMachineView(vm_id, self.bot)
            self.bot.add_view(view)

            select_view = VendingMachineCog.ProductSelectView(vm_id, self.bot)
            self.bot.add_view(select_view)

        notif_data = load_stock_notification_data()
        for panel_id, p_info in (notif_data.get("panels") or {}).items():
            if isinstance(p_info, dict):
                role_id = int(p_info.get("role_id", 0) or 0)
                if role_id:
                    self.bot.add_view(VendingMachineCog.NotificationRolePanelView(panel_id, role_id))

        products_data = []
        for vm_data in vending_data.values():
            if isinstance(vm_data, dict):
                products_data.extend(vm_data.get("products", []))

        if products_data:
            stock_view = VendingMachineCog.ProductSelectViewForStock(products_data, bot=self.bot)
            self.bot.add_view(stock_view)

            withdraw_view = VendingMachineCog.WithdrawStockView(products_data, 1, bot=self.bot)
            self.bot.add_view(withdraw_view)

            content_view = VendingMachineCog.ContentView(products_data)
            self.bot.add_view(content_view)

        self.bot.add_view(VendingMachineCog.DeliveryCopyView("", ""))
        self.bot.add_view(VendingMachineCog.CouponCopyView(""))

    # =========================================================
    # 通知ロールパネル（永続 View）
    # =========================================================

    class NotificationRolePanelView(ui.View):
        def __init__(self, panel_id: str, role_id: int):
            super().__init__(timeout=None)
            self.panel_id = panel_id
            self.role_id = role_id

            accept_btn = ui.Button(
                label="通知を受け取る",
                style=discord.ButtonStyle.success,
                emoji="✅",
                custom_id=f"notif_role_add_{panel_id}",
            )
            remove_btn = ui.Button(
                label="通知解除",
                style=discord.ButtonStyle.secondary,
                emoji="✖",
                custom_id=f"notif_role_remove_{panel_id}",
            )
            accept_btn.callback = self._on_accept
            remove_btn.callback = self._on_remove
            self.add_item(accept_btn)
            self.add_item(remove_btn)

        def _get_role(self, interaction: discord.Interaction) -> discord.Role | None:
            notif_data = load_stock_notification_data()
            p_info = (notif_data.get("panels") or {}).get(self.panel_id, {})
            role_id = int(p_info.get("role_id") or self.role_id or 0)
            if not interaction.guild or not role_id:
                return None
            return interaction.guild.get_role(role_id)

        async def _on_accept(self, interaction: discord.Interaction):
            # Discord requires an interaction acknowledgement within ~3 seconds.
            # Role API calls can take longer, so defer before doing any work.
            await interaction.response.defer(ephemeral=True, thinking=True)
            if not interaction.guild or not isinstance(interaction.user, discord.Member):
                return await interaction.followup.send("サーバー内で実行してください。", ephemeral=True)
            role = self._get_role(interaction)
            if not role:
                return await interaction.followup.send("付与対象のロールが見つかりません。", ephemeral=True)
            if role in interaction.user.roles:
                return await interaction.followup.send(f"すでに {role.mention} を所持しています。", ephemeral=True)
            bot_member = interaction.guild.me
            if bot_member and role >= bot_member.top_role:
                return await interaction.followup.send(
                    "BOTのロールより付与対象ロールが上、または同じ位置です。\n"
                    "サーバー設定でBOTのロールを対象ロールより上に移動してください。",
                    ephemeral=True,
                )
            try:
                await interaction.user.add_roles(role, reason="在庫通知ロールパネル")
                await interaction.followup.send(
                    f"✅ {role.mention} を付与しました。", ephemeral=True, allowed_mentions=NO_PING
                )
            except discord.Forbidden:
                await interaction.followup.send("BOTの権限不足またはロール階層の問題でロールを付与できません。", ephemeral=True)
            except discord.HTTPException as e:
                await interaction.followup.send(f"ロール付与に失敗しました（Discord APIエラー）: {e}", ephemeral=True)
            except Exception as e:
                await interaction.followup.send(f"ロール付与中に予期しないエラーが発生しました: {type(e).__name__}: {e}", ephemeral=True)

        async def _on_remove(self, interaction: discord.Interaction):
            await interaction.response.defer(ephemeral=True, thinking=True)
            if not interaction.guild or not isinstance(interaction.user, discord.Member):
                return await interaction.followup.send("サーバー内で実行してください。", ephemeral=True)
            role = self._get_role(interaction)
            if not role:
                return await interaction.followup.send("解除対象のロールが見つかりません。", ephemeral=True)
            if role not in interaction.user.roles:
                return await interaction.followup.send(f"{role.mention} は付与されていません。", ephemeral=True)
            try:
                await interaction.user.remove_roles(role, reason="在庫通知ロールパネル解除")
                await interaction.followup.send(
                    f"✖ {role.mention} を解除しました。", ephemeral=True, allowed_mentions=NO_PING
                )
            except discord.Forbidden:
                await interaction.followup.send("BOTの権限不足またはロール階層の問題でロールを解除できません。", ephemeral=True)
            except discord.HTTPException as e:
                await interaction.followup.send(f"ロール解除に失敗しました（Discord APIエラー）: {e}", ephemeral=True)
            except Exception as e:
                await interaction.followup.send(f"ロール解除中に予期しないエラーが発生しました: {type(e).__name__}: {e}", ephemeral=True)

    # =========================================================
    # 商品使い方・規約 追加／削除 コマンド
    # =========================================================

    class GuideEditModal(ui.Modal, title="使い方・規約を追加／編集"):
        guide_input = ui.TextInput(
            label="使い方・規約（:emoji: / アニメ絵文字対応）",
            style=discord.TextStyle.long,
            placeholder="例: :emoji: 利用規約を入力してください\n改行も反映されます。",
            required=True,
            max_length=3500,
        )

        def __init__(self, vending_machine_id: str, product: dict, bot: commands.Bot):
            super().__init__(timeout=300)
            self.vending_machine_id = vending_machine_id
            self.product = product
            self.bot = bot
            self.guide_input.default = (product.get("guide_terms") or "")[:3500]

        async def on_submit(self, interaction: discord.Interaction):
            await interaction.response.defer(ephemeral=True)
            try:
                resolved_text = resolve_custom_emojis(self.guide_input.value or "", interaction.guild).strip()
                vending_data = load_json(VENDING_DATA_FILE)
                vm = vending_data.get(self.vending_machine_id)
                if not vm or vm.get("owner_id") != str(interaction.user.id):
                    return await interaction.followup.send("指定された自販機が見つかりません。", ephemeral=True)

                updated = False
                for p in vm.get("products", []):
                    if p.get("product_id") == self.product.get("product_id"):
                        p["guide_terms"] = resolved_text
                        updated = True
                        break
                if not updated:
                    return await interaction.followup.send("対象の商品が見つかりません。", ephemeral=True)

                save_json(VENDING_DATA_FILE, vending_data)
                layout = build_panel_layout(
                    "使い方・規約を保存しました",
                    resolved_text or "（空）",
                    color=discord.Color.green(),
                    fields=[
                        ("自販機", f"```{vm.get('name', '不明')}```"),
                        ("商品名", f"```{self.product.get('name', '不明')}```"),
                    ],
                    footer=PANEL_DEV_TEXT,
                )
                await send_v2_response(interaction, layout, ephemeral=True, allowed_mentions=NO_PING)
            except Exception as e:
                await handle_error(interaction, e)

    class GuideProductSelectForEdit(ui.Select):
        def __init__(self, vending_machine_id: str, products: list, bot: commands.Bot):
            self.vending_machine_id = vending_machine_id
            self.products = products
            self.bot = bot
            options = [
                discord.SelectOption(
                    label=p.get("name", "商品名未設定")[:100],
                    value=p["product_id"],
                    description=("登録済み" if (p.get("guide_terms") or "").strip() else "未登録"),
                    emoji=p.get("emoji"),
                )
                for p in products
            ][:25]
            super().__init__(placeholder="使い方・規約を追加／編集する商品を選択...", options=options)

        async def callback(self, interaction: discord.Interaction):
            product = next((p for p in self.products if p["product_id"] == self.values[0]), None)
            if not product:
                return await interaction.response.send_message("商品が見つかりません。", ephemeral=True)
            await interaction.response.send_modal(
                VendingMachineCog.GuideEditModal(self.vending_machine_id, product, self.bot)
            )

    class GuideProductSelectForDelete(ui.Select):
        def __init__(self, vending_machine_id: str, products: list):
            self.vending_machine_id = vending_machine_id
            self.products = products
            options = [
                discord.SelectOption(
                    label=p.get("name", "商品名未設定")[:100],
                    value=p["product_id"],
                    description=("登録済み" if (p.get("guide_terms") or "").strip() else "未登録"),
                    emoji=p.get("emoji"),
                )
                for p in products
            ][:25]
            super().__init__(placeholder="使い方・規約を削除する商品を選択...", options=options)

        async def callback(self, interaction: discord.Interaction):
            await interaction.response.defer(ephemeral=True)
            vending_data = load_json(VENDING_DATA_FILE)
            vm = vending_data.get(self.vending_machine_id)
            if not vm or vm.get("owner_id") != str(interaction.user.id):
                return await interaction.followup.send("指定された自販機が見つかりません。", ephemeral=True)

            target_name = None
            for p in vm.get("products", []):
                if p.get("product_id") == self.values[0]:
                    target_name = p.get("name", "不明")
                    p["guide_terms"] = ""
                    break

            if target_name is None:
                return await interaction.followup.send("対象の商品が見つかりません。", ephemeral=True)

            save_json(VENDING_DATA_FILE, vending_data)
            layout = build_panel_layout(
                "使い方・規約を削除しました",
                f"商品「{target_name}」の使い方・規約を削除しました。",
                color=discord.Color.green(),
                footer=PANEL_DEV_TEXT,
            )
            await send_v2_response(interaction, layout, ephemeral=True)

    @app_commands.command(name="商品規約追加", description="商品の使い方・規約を追加／編集します（:emoji:・アニメ絵文字対応）")
    @is_allowed()
    @app_commands.autocomplete(vending_machine_id=vending_machine_autocomplete)
    @app_commands.describe(vending_machine_id="対象の自販機")
    async def vm_add_guide(self, interaction: discord.Interaction, vending_machine_id: str):
        await interaction.response.defer(ephemeral=True)
        vending_data = load_json(VENDING_DATA_FILE)
        vm = vending_data.get(vending_machine_id)
        if not vm or vm.get("owner_id") != str(interaction.user.id):
            return await interaction.followup.send("指定された自販機が見つかりません。", ephemeral=True)

        products = vm.get("products", [])
        if not products:
            return await interaction.followup.send("商品が登録されていません。", ephemeral=True)

        select_item = VendingMachineCog.GuideProductSelectForEdit(vending_machine_id, products, self.bot)
        layout = build_panel_layout(
            "商品規約追加",
            f"自販機「{vm['name']}」の対象商品を選択してください。",
            color=discord.Color.blurple(),
            items=[clone_select(select_item)],
            footer=PANEL_DEV_TEXT,
        )
        await send_v2_response(interaction, layout, ephemeral=True)

    @app_commands.command(name="商品規約削除", description="商品の使い方・規約を削除します")
    @is_allowed()
    @app_commands.autocomplete(vending_machine_id=vending_machine_autocomplete)
    @app_commands.describe(vending_machine_id="対象の自販機")
    async def vm_delete_guide(self, interaction: discord.Interaction, vending_machine_id: str):
        await interaction.response.defer(ephemeral=True)
        vending_data = load_json(VENDING_DATA_FILE)
        vm = vending_data.get(vending_machine_id)
        if not vm or vm.get("owner_id") != str(interaction.user.id):
            return await interaction.followup.send("指定された自販機が見つかりません。", ephemeral=True)

        products = vm.get("products", [])
        if not products:
            return await interaction.followup.send("商品が登録されていません。", ephemeral=True)

        select_item = VendingMachineCog.GuideProductSelectForDelete(vending_machine_id, products)
        layout = build_panel_layout(
            "商品規約削除",
            f"自販機「{vm['name']}」の対象商品を選択してください。",
            color=discord.Color.red(),
            items=[clone_select(select_item)],
            footer=PANEL_DEV_TEXT,
        )
        await send_v2_response(interaction, layout, ephemeral=True)

    # =========================================================
    # 通知ロールパネル ・ 解除 コマンド
    # =========================================================

    @app_commands.command(name="通知ロールパネル", description="在庫追加通知ロールを受け取るパネルを送信します")
    @is_allowed()
    @app_commands.autocomplete(vending_machine_id=vending_machine_autocomplete)
    @app_commands.describe(
        title="パネルのタイトル",
        description="パネルの説明文",
        role="付与するロール",
        vending_machine_id="紐付ける自販機（任意・在庫追加通知と連携）",
        channel="送信先チャンネル（未指定で現在のチャンネル）",
    )
    async def notification_role_panel(
        self,
        interaction: discord.Interaction,
        title: str,
        description: str,
        role: discord.Role,
        vending_machine_id: str = None,
        channel: discord.TextChannel = None,
    ):
        await interaction.response.defer(ephemeral=True)
        try:
            if not interaction.guild:
                return await interaction.followup.send("サーバー内で実行してください。", ephemeral=True)

            target_channel = channel or interaction.channel
            panel_id = str(uuid.uuid4())
            resolved_title = resolve_custom_emojis(title, interaction.guild)
            resolved_desc = resolve_custom_emojis(description, interaction.guild)

            layout = build_notification_role_panel_layout(panel_id, resolved_title, resolved_desc, role.id)
            sent_msg = await target_channel.send(view=layout, allowed_mentions=NO_PING)

            notif_data = load_stock_notification_data()
            panels = notif_data.setdefault("panels", {})
            panels[panel_id] = {
                "panel_id": panel_id,
                "guild_id": interaction.guild.id,
                "channel_id": target_channel.id,
                "message_id": sent_msg.id,
                "role_id": role.id,
                "title": resolved_title,
                "description": resolved_desc,
                "owner_id": str(interaction.user.id),
                "vending_machine_id": vending_machine_id,
            }

            if vending_machine_id:
                vending_data = load_json(VENDING_DATA_FILE)
                vm = vending_data.get(vending_machine_id)
                if vm and vm.get("owner_id") == str(interaction.user.id):
                    by_vm = notif_data.setdefault("by_vm", {})
                    by_vm[vending_machine_id] = {
                        "panel_id": panel_id,
                        "channel_id": target_channel.id,
                        "role_id": role.id,
                        "guild_id": interaction.guild.id,
                    }

            save_stock_notification_data(notif_data)
            self.bot.add_view(VendingMachineCog.NotificationRolePanelView(panel_id, role.id))

            await interaction.followup.send(
                f"通知ロールパネルを {target_channel.mention} に送信しました。\n**Panel ID:** `{panel_id}`",
                ephemeral=True,
            )
        except Exception as e:
            await handle_error(interaction, e)

    @app_commands.command(name="通知ロールパネル解除", description="通知ロールパネルと在庫追加通知設定を解除します")
    @is_allowed()
    @app_commands.autocomplete(panel_id=notification_panel_autocomplete)
    @app_commands.describe(panel_id="解除する通知ロールパネル")
    async def notification_role_panel_remove(self, interaction: discord.Interaction, panel_id: str):
        await interaction.response.defer(ephemeral=True)
        try:
            notif_data = load_stock_notification_data()
            panels = notif_data.setdefault("panels", {})
            info = panels.get(panel_id)
            if not info or info.get("owner_id") != str(interaction.user.id):
                return await interaction.followup.send("対象の通知ロールパネルが見つかりません。", ephemeral=True)

            ch_id = info.get("channel_id")
            msg_id = info.get("message_id")
            if ch_id and msg_id:
                channel = self.bot.get_channel(int(ch_id))
                if channel:
                    try:
                        msg = await channel.fetch_message(int(msg_id))
                        await msg.delete()
                    except Exception:
                        pass

            vm_id = info.get("vending_machine_id")
            by_vm = notif_data.setdefault("by_vm", {})
            if vm_id and by_vm.get(vm_id, {}).get("panel_id") == panel_id:
                del by_vm[vm_id]
            for k, v in list(by_vm.items()):
                if isinstance(v, dict) and v.get("panel_id") == panel_id:
                    del by_vm[k]

            del panels[panel_id]
            save_stock_notification_data(notif_data)

            await interaction.followup.send("通知ロールパネルを解除しました。", ephemeral=True)
        except Exception as e:
            await handle_error(interaction, e)

    # =========================================================
    # 既存コマンド群
    # =========================================================

    @app_commands.command(name="自販機作成", description="自販機を作成します")
    @is_allowed()
    @app_commands.describe(name="自販機の名前")
    async def vm_create(self, interaction: discord.Interaction, name: str):
        await interaction.response.defer(ephemeral=True)
        user_id = str(interaction.user.id)
        vending_data = load_json(VENDING_DATA_FILE)
        new_vm_id = str(uuid.uuid4())
        paypay_data = load_paypay_data()
        paypay_id = user_id if user_id in paypay_data else None

        vending_data[new_vm_id] = {
            "name": name,
            "owner_id": user_id,
            "paypay_id": paypay_id,
            "log_channel_id": None,
            "private_log_channel_id": None,
            "products": [],
            "orders": {},
            "panel_messages": []
        }
        save_json(VENDING_DATA_FILE, vending_data)

        if paypay_id:
            await interaction.followup.send(f"自販機「{name}」を作成しました。\n**自販機ID:** `{new_vm_id}`", ephemeral=True)
        else:
            await interaction.followup.send(f"自販機「{name}」を作成しました。\n**自販機ID:** `{new_vm_id}`\nPayPayアカウントが未登録です。`/paypay登録` を実行してください。", ephemeral=True)

    @app_commands.command(name="売上割合振り分け", description="自販機の売上受け取りPayPayアカウントと割合を設定します")
    @is_allowed()
    @app_commands.autocomplete(vending_machine_id=vending_machine_autocomplete)
    @app_commands.describe(vending_machine_id="設定する自販機")
    async def vm_payout_split(self, interaction: discord.Interaction, vending_machine_id: str):
        await interaction.response.defer(ephemeral=True)
        try:
            if not interaction.guild:
                return await interaction.followup.send("サーバー内で実行してください。", ephemeral=True)

            vending_data = load_json(VENDING_DATA_FILE)
            vm = vending_data.get(vending_machine_id)
            if not vm or vm.get("owner_id") != str(interaction.user.id):
                return await interaction.followup.send("指定された自販機が見つかりません。", ephemeral=True)

            server_paypay = await get_server_paypay_accounts(interaction.guild)
            ensure_payout_settings(vm, server_paypay, interaction.guild.id)
            save_json(VENDING_DATA_FILE, vending_data)

            layout = build_payout_settings_layout(
                vending_machine_id, vm, interaction.guild, server_paypay, str(interaction.user.id), self.bot
            )
            await send_v2_response(interaction, layout, ephemeral=True)
        except Exception as e:
            await handle_error(interaction, e)

    class AddPayoutAccountModal(ui.Modal, title="受け取りアカウント追加"):
        def __init__(self, vm_id: str, paypay_user_id: str, masked_phone: str, has_main: bool, owner_user_id: str, bot: commands.Bot):
            super().__init__(timeout=300)
            self.vm_id = vm_id
            self.paypay_user_id = paypay_user_id
            self.masked_phone = masked_phone
            self.owner_user_id = owner_user_id
            self.bot = bot

            default_role = "サブ" if has_main else "メイン"
            default_pct = "30" if has_main else "100"

            self.role_input = ui.TextInput(
                label=f"種別（メイン / サブ / 予備） [{masked_phone}]",
                placeholder="メイン / サブ / 予備 のいずれかを入力",
                default=default_role, required=True, max_length=10,
            )
            self.add_item(self.role_input)

            self.pct_input = ui.TextInput(
                label="割合（%）", placeholder="0〜100 の整数（予備の場合は 0）",
                default=default_pct, required=True, max_length=3,
            )
            self.add_item(self.pct_input)

            self.min_amount_input = ui.TextInput(
                label="条件金額（円以上・条件なしなら0）", placeholder="例: 10000（10,000円以上）",
                default="0", required=False, max_length=12,
            )
            self.add_item(self.min_amount_input)

        async def on_submit(self, interaction: discord.Interaction):
            try:
                role_type = parse_payout_role(self.role_input.value)
                if role_type is None:
                    return await interaction.response.send_message("種別は「メイン」「サブ」「予備」のいずれかを入力してください。", ephemeral=True)
                try:
                    pct = int((self.pct_input.value or "").strip())
                except ValueError:
                    return await interaction.response.send_message("割合には 0〜100 の整数を入力してください。", ephemeral=True)
                if pct < 0 or pct > 100:
                    return await interaction.response.send_message("割合は 0〜100 の範囲で入力してください。", ephemeral=True)
                if role_type == "backup":
                    pct = 0
                min_amount = parse_min_amount(self.min_amount_input.value)
                if min_amount is None:
                    return await interaction.response.send_message("条件金額には 0 以上の整数を入力してください。", ephemeral=True)
                if not interaction.guild:
                    return await interaction.response.send_message("サーバー内で実行してください。", ephemeral=True)

                server_paypay = await get_server_paypay_accounts(interaction.guild)
                if self.paypay_user_id not in server_paypay:
                    return await interaction.response.send_message("このPayPayアカウントは現在このサーバーに登録されていません。", ephemeral=True)

                vending_data = load_json(VENDING_DATA_FILE)
                vm = vending_data.get(self.vm_id)
                if not vm or vm.get("owner_id") != str(self.owner_user_id):
                    return await interaction.response.send_message("指定された自販機が見つかりません。", ephemeral=True)

                ps = ensure_payout_settings(vm, server_paypay, interaction.guild.id)
                accounts = ps.get("accounts", [])
                if len(accounts) >= MAX_PAYOUT_ACCOUNTS:
                    return await interaction.response.send_message(f"受け取りアカウントは最大{MAX_PAYOUT_ACCOUNTS}件までです。", ephemeral=True)
                if any(str(a.get("paypay_user_id")) == self.paypay_user_id for a in accounts):
                    return await interaction.response.send_message("このPayPayアカウントは既に追加されています。", ephemeral=True)

                accounts.append({
                    "paypay_user_id": self.paypay_user_id,
                    "role_type": role_type,
                    "percentage": pct,
                    "min_amount": min_amount,
                })
                ps["accounts"] = sort_payout_accounts(accounts)
                if ps.get("ratio_mode") == "auto":
                    recalculate_auto_ratios(ps)
                sync_primary_paypay_id(vm, ps)
                save_json(VENDING_DATA_FILE, vending_data)

                layout = build_payout_settings_layout(self.vm_id, vm, interaction.guild, server_paypay, self.owner_user_id, self.bot)
                try:
                    await interaction.response.edit_message(view=layout)
                except Exception:
                    await send_v2_response(interaction, layout, ephemeral=True)
            except Exception as e:
                await handle_error(interaction, e)

    class EditPayoutAccountModal(ui.Modal, title="アカウント設定編集"):
        def __init__(self, vm_id: str, account_index: int, account: dict, owner_user_id: str, bot: commands.Bot):
            super().__init__(timeout=300)
            self.vm_id = vm_id
            self.account_index = account_index
            self.owner_user_id = owner_user_id
            self.bot = bot

            current_role_label = PAYOUT_ROLE_LABELS.get(account.get("role_type", "sub"), "サブ")
            current_pct = str(int(account.get("percentage", 0) or 0))
            current_min = str(int(account.get("min_amount", 0) or 0))

            self.role_input = ui.TextInput(label="種別（メイン / サブ / 予備）", default=current_role_label, required=True, max_length=10)
            self.add_item(self.role_input)
            self.pct_input = ui.TextInput(label="割合（%）", default=current_pct, required=True, max_length=3)
            self.add_item(self.pct_input)
            self.min_amount_input = ui.TextInput(label="条件金額（円以上・条件なしなら0）", default=current_min, required=False, max_length=12)
            self.add_item(self.min_amount_input)

        async def on_submit(self, interaction: discord.Interaction):
            try:
                role_type = parse_payout_role(self.role_input.value)
                if role_type is None:
                    return await interaction.response.send_message("種別は「メイン」「サブ」「予備」のいずれかを入力してください。", ephemeral=True)
                try:
                    pct = int((self.pct_input.value or "").strip())
                except ValueError:
                    return await interaction.response.send_message("割合には 0〜100 の整数を入力してください。", ephemeral=True)
                if pct < 0 or pct > 100:
                    return await interaction.response.send_message("割合は 0〜100 の範囲で入力してください。", ephemeral=True)
                if role_type == "backup":
                    pct = 0
                min_amount = parse_min_amount(self.min_amount_input.value)
                if min_amount is None:
                    return await interaction.response.send_message("条件金額には 0 以上の整数を入力してください。", ephemeral=True)

                server_paypay = await get_server_paypay_accounts(interaction.guild)
                vending_data = load_json(VENDING_DATA_FILE)
                vm = vending_data.get(self.vm_id)
                if not vm or vm.get("owner_id") != str(self.owner_user_id):
                    return await interaction.response.send_message("指定された自販機が見つかりません。", ephemeral=True)

                ps = ensure_payout_settings(vm, server_paypay, interaction.guild.id if interaction.guild else None)
                accounts = ps.get("accounts", [])
                if self.account_index < 0 or self.account_index >= len(accounts):
                    return await interaction.response.send_message("対象のアカウントが見つかりません。", ephemeral=True)

                accounts[self.account_index]["role_type"] = role_type
                accounts[self.account_index]["percentage"] = pct
                accounts[self.account_index]["min_amount"] = min_amount
                ps["accounts"] = sort_payout_accounts(accounts)
                if ps.get("ratio_mode") == "auto":
                    recalculate_auto_ratios(ps)
                sync_primary_paypay_id(vm, ps)
                save_json(VENDING_DATA_FILE, vending_data)

                layout = build_payout_settings_layout(self.vm_id, vm, interaction.guild, server_paypay, self.owner_user_id, self.bot)
                try:
                    await interaction.response.edit_message(view=layout)
                except Exception:
                    await send_v2_response(interaction, layout, ephemeral=True)
            except Exception as e:
                await handle_error(interaction, e)

    class PayoutRatioModal(ui.Modal, title="割合を変更"):
        def __init__(self, vm_id: str, target_accounts: list[dict], server_paypay: dict[str, dict], owner_user_id: str, bot: commands.Bot):
            super().__init__(timeout=300)
            self.vm_id = vm_id
            self.owner_user_id = owner_user_id
            self.bot = bot
            self.inputs: list[tuple[str, ui.TextInput]] = []

            all_paypay = load_paypay_data()
            for acc in target_accounts[:5]:
                uid = str(acc.get("paypay_user_id", ""))
                creds = server_paypay.get(uid) or all_paypay.get(uid, {})
                masked = mask_phone_number(creds.get("phone", "不明"))
                role_label = PAYOUT_ROLE_LABELS.get(acc.get("role_type", "sub"), "サブ")
                text_input = ui.TextInput(
                    label=f"{role_label} ({masked}) の割合 (%)"[:45],
                    placeholder="0〜100",
                    default=str(int(acc.get("percentage", 0) or 0)),
                    required=True,
                    max_length=3,
                )
                self.add_item(text_input)
                self.inputs.append((uid, text_input))

        async def on_submit(self, interaction: discord.Interaction):
            try:
                parsed: dict[str, int] = {}
                for uid, text_input in self.inputs:
                    try:
                        val = int((text_input.value or "").strip())
                    except ValueError:
                        return await interaction.response.send_message("割合には 0〜100 の整数を入力してください。", ephemeral=True)
                    if val < 0 or val > 100:
                        return await interaction.response.send_message("割合は 0〜100 の範囲で入力してください。", ephemeral=True)
                    parsed[uid] = val

                total = sum(parsed.values())
                if total != 100:
                    return await interaction.response.send_message(f"割合の合計は 100% になるように設定してください（現在の入力合計: {total}%）。", ephemeral=True)

                server_paypay = await get_server_paypay_accounts(interaction.guild)
                vending_data = load_json(VENDING_DATA_FILE)
                vm = vending_data.get(self.vm_id)
                if not vm or vm.get("owner_id") != str(self.owner_user_id):
                    return await interaction.response.send_message("指定された自販機が見つかりません。", ephemeral=True)

                ps = ensure_payout_settings(vm, server_paypay, interaction.guild.id if interaction.guild else None)
                for acc in ps.get("accounts", []):
                    uid = str(acc.get("paypay_user_id", ""))
                    if acc.get("role_type") == "backup":
                        acc["percentage"] = 0
                    elif uid in parsed:
                        acc["percentage"] = parsed[uid]

                ps["ratio_mode"] = "manual"
                sync_primary_paypay_id(vm, ps)
                save_json(VENDING_DATA_FILE, vending_data)

                layout = build_payout_settings_layout(self.vm_id, vm, interaction.guild, server_paypay, self.owner_user_id, self.bot)
                try:
                    await interaction.response.edit_message(view=layout)
                except Exception:
                    await send_v2_response(interaction, layout, ephemeral=True)
            except Exception as e:
                await handle_error(interaction, e)

    @app_commands.command(name="公開ログ設定", description="公開販売ログを送信するチャンネルを設定します")
    @is_allowed()
    @app_commands.autocomplete(vending_machine_id=vending_machine_autocomplete)
    @app_commands.describe(vending_machine_id="自販機", channel="ログを送信するチャンネル")
    async def vm_set_log(self, interaction: discord.Interaction, vending_machine_id: str, channel: discord.TextChannel):
        await interaction.response.defer(ephemeral=True)
        vending_data = load_json(VENDING_DATA_FILE)
        vm = vending_data.get(vending_machine_id)
        if not vm or vm.get("owner_id") != str(interaction.user.id):
            return await interaction.followup.send("指定された自販機が見つかりません。", ephemeral=True)
        vm["log_channel_id"] = channel.id
        save_json(VENDING_DATA_FILE, vending_data)
        await interaction.followup.send(f"自販機「{vm['name']}」のログチャンネルを {channel.mention} に設定しました。", ephemeral=True)

    @app_commands.command(name="非公開ログ設定", description="非公開販売ログを送信するチャンネルを設定します")
    @is_allowed()
    @app_commands.autocomplete(vending_machine_id=vending_machine_autocomplete)
    @app_commands.describe(vending_machine_id="自販機", channel="ログを送信するチャンネル")
    async def vm_set_private_log(self, interaction: discord.Interaction, vending_machine_id: str, channel: discord.TextChannel):
        await interaction.response.defer(ephemeral=True)
        vending_data = load_json(VENDING_DATA_FILE)
        vm = vending_data.get(vending_machine_id)
        if not vm or vm.get("owner_id") != str(interaction.user.id):
            return await interaction.followup.send("指定された自販機が見つかりません。", ephemeral=True)
        vm["private_log_channel_id"] = channel.id
        save_json(VENDING_DATA_FILE, vending_data)
        await interaction.followup.send(f"自販機「{vm['name']}」の非公開ログチャンネルを {channel.mention} に設定しました。", ephemeral=True)

    @app_commands.command(name="商品追加", description="指定した自販機に新しい商品を追加します")
    @is_allowed()
    @app_commands.autocomplete(vending_machine_id=vending_machine_autocomplete)
    @app_commands.describe(
        vending_machine_id="商品を登録する自販機", name="商品名", price="価格",
        max_order="最大注文数（未指定で在庫数と同じ）", description="商品説明（任意）", emoji="商品絵文字"
    )
    async def vm_add_product(
        self, interaction: discord.Interaction, vending_machine_id: str, name: str,
        price: int, max_order: int = None, description: str = None, emoji: str = None
    ):
        await interaction.response.defer(ephemeral=True)
        if price < 0:
            return await interaction.followup.send("価格は0以上で入力してください。", ephemeral=True)
        if max_order is not None and max_order <= 0:
            return await interaction.followup.send("最大注文数は1以上で入力してください。", ephemeral=True)

        vending_data = load_json(VENDING_DATA_FILE)
        vm = vending_data.get(vending_machine_id)
        if not vm or vm.get("owner_id") != str(interaction.user.id):
            return await interaction.followup.send("指定された自販機が見つかりません。", ephemeral=True)

        product_id = str(uuid.uuid4())
        stock_file_path = os.path.join(STOCK_DIR_BASE, f"{product_id}.txt")
        with open(stock_file_path, "w", encoding="utf-8") as f:
            pass

        new_product = {
            "product_id": product_id,
            "name": name,
            "description": description or "",
            "price": price,
            "max_order": max_order,
            "emoji": emoji,
            "stock_file": stock_file_path,
            "infinite_stock": False,
            "infinite_content": None,
            "sales_count": 0,
            "purchase_message": "",
            "product_link": "",
            "support_message": "",
            "guide_terms": "",
        }
        vm["products"].append(new_product)
        save_json(VENDING_DATA_FILE, vending_data)
        await refresh_vending_panels(self.bot, vending_machine_id)

        max_order_text = f"{max_order}個" if max_order is not None else "在庫数に連動"
        await interaction.followup.send(
            f"自販機「{vm['name']}」に商品「{name}」を追加しました。\n**価格:** {price}円 / **最大注文数:** {max_order_text}",
            ephemeral=True
        )

    @app_commands.command(name="注文確認", description="VM Order ID から注文内容を確認します")
    @app_commands.describe(order_id="確認する VM Order ID")
    async def vm_check_order(self, interaction: discord.Interaction, order_id: str):
        await interaction.response.defer(ephemeral=True)
        try:
            vm_id, vm_data, order_data = find_order_by_id(order_id)
            if not vm_id or not order_data:
                layout = build_panel_layout("注文内容確認", f"指定された VM Order ID (`{order_id.strip()}`) の注文が見つかりませんでした。", color=discord.Color.red(), footer=PANEL_DEV_TEXT)
                return await send_v2_response(interaction, layout, ephemeral=True)

            product_name = order_data.get("product_name", "不明")
            quantity = order_data.get("quantity", 1)
            price = order_data.get("price", 0)
            content = order_data.get("content") or "なし"
            created_at = order_data.get("created_at") or "不明"
            exchanged_coupon = order_data.get("exchanged_coupon")
            resolved_order_id = order_data.get("vm_order_id", order_id.strip())

            fields = [
                ("VM Order ID", f"`{resolved_order_id}`"),
                ("商品名 / 購入数 / 支払金額", f"```{product_name} / {quantity}個 / {price}円```"),
                ("購入日時", f"```{created_at}```"),
                ("商品内容", f"```{content}```"),
            ]
            if exchanged_coupon:
                fields.append(("交換済みクーポン", f"`{exchanged_coupon}`"))

            exchange_view = VendingMachineCog.OrderExchangeView(vm_id, resolved_order_id, bool(exchanged_coupon), self.bot)
            cloned_items = [clone_button(b) for b in exchange_view.children if isinstance(b, ui.Button)]
            layout = build_panel_layout("注文内容確認", "ご自身の注文情報と商品内容です。", color=discord.Color.blue(), fields=fields, items=cloned_items, footer=PANEL_DEV_TEXT)
            await send_v2_response(interaction, layout, ephemeral=True)
        except Exception as e:
            await handle_error(interaction, e)

    @app_commands.command(name="購入完了メッセージ詳細", description="商品ごとの購入完了メッセージ・商品リンク・サポートメッセージを設定します")
    @is_allowed()
    @app_commands.autocomplete(vending_machine_id=vending_machine_autocomplete)
    @app_commands.describe(vending_machine_id="対象の商品がある自販機")
    async def vm_purchase_message_detail(self, interaction: discord.Interaction, vending_machine_id: str):
        await interaction.response.defer(ephemeral=True)
        vending_data = load_json(VENDING_DATA_FILE)
        vm = vending_data.get(vending_machine_id)
        if not vm or vm.get("owner_id") != str(interaction.user.id):
            return await interaction.followup.send("指定された自販機が見つかりません。", ephemeral=True)
        products = vm.get("products", [])
        if not products:
            return await interaction.followup.send("設定できる商品がありません。", ephemeral=True)
        view = VendingMachineCog.PurchaseMessageDetailSelectView(products, vending_machine_id)
        cloned_items = [clone_select(s) for s in view.children if isinstance(s, ui.Select)]
        layout = build_panel_layout("購入完了メッセージ詳細設定", f"自販機「{vm['name']}」の購入完了メッセージ詳細を設定する商品を選択してください:", color=discord.Color.blue(), items=cloned_items, footer=PANEL_DEV_TEXT)
        await send_v2_response(interaction, layout, ephemeral=True)

    @app_commands.command(name="在庫追加", description="商品の在庫を追加します")
    @is_allowed()
    @app_commands.autocomplete(vending_machine_id=vending_machine_autocomplete)
    @app_commands.describe(vending_machine_id="自販機", stock_type="在庫タイプ", stock_file="在庫ファイル(txtのみ)")
    @app_commands.choices(stock_type=[
        app_commands.Choice(name="有限", value="finite"),
        app_commands.Choice(name="無限", value="infinite")
    ])
    async def vm_add_stock(self, interaction: discord.Interaction, vending_machine_id: str, stock_type: str, stock_file: discord.Attachment = None):
        await interaction.response.defer(ephemeral=True)
        if stock_file and not stock_file.filename.endswith(".txt"):
            return await interaction.followup.send("ファイル形式は.txtのみ対応しています。", ephemeral=True)
        vending_data = load_json(VENDING_DATA_FILE)
        vm = vending_data.get(vending_machine_id)
        if not vm or vm.get("owner_id") != str(interaction.user.id):
            return await interaction.followup.send("指定された自販機が見つかりません。", ephemeral=True)
        products = vm.get("products")
        if not products:
            return await interaction.followup.send("在庫を追加できる商品がありません。", ephemeral=True)
        view = VendingMachineCog.ProductSelectViewForStock(products, stock_file, stock_type, bot=self.bot)
        cloned_items = [clone_select(s) for s in view.children if isinstance(s, ui.Select)]
        layout = build_panel_layout("在庫追加", "在庫追加を行う商品を選択してください:", color=discord.Color.blue(), items=cloned_items, footer=PANEL_DEV_TEXT)
        await send_v2_response(interaction, layout, ephemeral=True)

    @app_commands.command(name="自販機設置", description="自販機パネルを設置します")
    @is_allowed()
    @app_commands.autocomplete(vending_machine_id=vending_machine_autocomplete)
    @app_commands.describe(vending_machine_id="設置する自販機", panel_title="パネルのタイトル", panel_description="パネルの説明文", panel_image="パネルの画像")
    async def vm_setup(self, interaction: discord.Interaction, vending_machine_id: str, panel_title: str = None, panel_description: str = None, panel_image: discord.Attachment = None):
        await interaction.response.defer(ephemeral=True)
        vending_data = load_json(VENDING_DATA_FILE)
        vm = vending_data.get(vending_machine_id)
        if not vm:
            return await interaction.followup.send("指定された自販機が見つかりません。", ephemeral=True)
        img_url = panel_image.url if panel_image else None
        layout = build_vending_panel_layout(vending_machine_id, vm, self.bot, panel_title=panel_title, panel_description=panel_description, panel_image_url=img_url)
        sent_msg = await interaction.channel.send(view=layout, allowed_mentions=NO_PING)
        register_panel_message(vending_machine_id, interaction.channel.id, sent_msg.id, title=panel_title, description=panel_description, image_url=img_url)
        await interaction.followup.send("自販機パネルを設置しました。", ephemeral=True)

    @app_commands.command(name="在庫引出", description="商品の在庫を引き出します")
    @is_allowed()
    @app_commands.autocomplete(vending_machine_id=vending_machine_autocomplete)
    @app_commands.describe(vending_machine_id="自販機", quantity="数量")
    async def vm_withdraw_stock(self, interaction: discord.Interaction, vending_machine_id: str, quantity: int):
        await interaction.response.defer(ephemeral=True)
        if quantity <= 0:
            return await interaction.followup.send("引出数量は1以上で指定してください。", ephemeral=True)
        vending_data = load_json(VENDING_DATA_FILE)
        vm = vending_data.get(vending_machine_id)
        if not vm or vm.get("owner_id") != str(interaction.user.id):
            return await interaction.followup.send("指定された自販機が見つかりません。", ephemeral=True)
        products = vm.get("products")
        if not products:
            return await interaction.followup.send("引出できる商品がありません。", ephemeral=True)
        view = VendingMachineCog.WithdrawStockView(products, quantity, bot=self.bot)
        cloned_items = [clone_select(s) for s in view.children if isinstance(s, ui.Select)]
        layout = build_panel_layout("在庫引出", "在庫引出を行う商品を選択してください:", color=discord.Color.blue(), items=cloned_items, footer=PANEL_DEV_TEXT)
        await send_v2_response(interaction, layout, ephemeral=True)

    @app_commands.command(name="在庫内容確認", description="商品の在庫内容を確認します")
    @is_allowed()
    @app_commands.autocomplete(vending_machine_id=vending_machine_autocomplete)
    @app_commands.describe(vending_machine_id="自販機")
    async def vm_check_stock_content(self, interaction: discord.Interaction, vending_machine_id: str):
        await interaction.response.defer(ephemeral=True)
        vending_data = load_json(VENDING_DATA_FILE)
        vm = vending_data.get(vending_machine_id)
        if not vm or vm.get("owner_id") != str(interaction.user.id):
            return await interaction.followup.send("指定された自販機が見つかりません。", ephemeral=True)
        products = vm.get("products")
        if not products:
            return await interaction.followup.send("内容を確認できる商品がありません。", ephemeral=True)
        view = VendingMachineCog.ContentView(products)
        cloned_items = [clone_select(s) for s in view.children if isinstance(s, ui.Select)]
        layout = build_panel_layout("在庫内容確認", "在庫内容確認を行う商品を選択してください:", color=discord.Color.blue(), items=cloned_items, footer=PANEL_DEV_TEXT)
        await send_v2_response(interaction, layout, ephemeral=True)

    @app_commands.command(name="商品削除", description="自販機から商品を完全に削除します")
    @is_allowed()
    @app_commands.autocomplete(vending_machine_id=vending_machine_autocomplete)
    @app_commands.describe(vending_machine_id="自販機")
    async def vm_delete_product(self, interaction: discord.Interaction, vending_machine_id: str):
        await interaction.response.defer(ephemeral=True)
        vending_data = load_json(VENDING_DATA_FILE)
        vm = vending_data.get(vending_machine_id)
        if not vm or vm.get("owner_id") != str(interaction.user.id):
            return await interaction.followup.send("指定された自販機が見つかりません。", ephemeral=True)
        products = vm.get("products")
        if not products:
            return await interaction.followup.send("削除できる商品がありません。", ephemeral=True)
        select_item = VendingMachineCog.ProductSelectForDelete(products, bot=self.bot)
        layout = build_panel_layout("商品削除", "削除する商品を選択してください:", color=discord.Color.red(), items=[clone_select(select_item)], footer=PANEL_DEV_TEXT)
        await send_v2_response(interaction, layout, ephemeral=True)

    @app_commands.command(name="商品情報変更", description="商品の各情報を変更します")
    @is_allowed()
    @app_commands.autocomplete(vending_machine_id=vending_machine_autocomplete)
    @app_commands.describe(vending_machine_id="自販機")
    async def vm_edit_product(self, interaction: discord.Interaction, vending_machine_id: str):
        await interaction.response.defer(ephemeral=True)
        vending_data = load_json(VENDING_DATA_FILE)
        vm = vending_data.get(vending_machine_id)
        if not vm or vm.get("owner_id") != str(interaction.user.id):
            return await interaction.followup.send("指定された自販機が見つかりません。", ephemeral=True)
        products = vm.get("products")
        if not products:
            return await interaction.followup.send("情報を変更できる商品がありません。", ephemeral=True)
        view = VendingMachineCog.EditProductView(products, vending_machine_id, bot=self.bot)
        cloned_items = [clone_select(s) for s in view.children if isinstance(s, ui.Select)]
        layout = build_panel_layout("商品情報変更", "情報を変更する商品を選択してください:", color=discord.Color.blue(), items=cloned_items, footer=PANEL_DEV_TEXT)
        await send_v2_response(interaction, layout, ephemeral=True)

    @app_commands.command(name="自販機削除", description="自販機を完全に削除します")
    @is_allowed()
    @app_commands.autocomplete(vending_machine_id=vending_machine_autocomplete)
    @app_commands.describe(vending_machine_id="削除する自販機")
    async def vm_delete(self, interaction: discord.Interaction, vending_machine_id: str):
        await interaction.response.defer(ephemeral=True)
        try:
            vending_data = load_json(VENDING_DATA_FILE)
            vm = vending_data.get(vending_machine_id)
            if not vm or vm.get("owner_id") != str(interaction.user.id):
                return await interaction.followup.send("指定された自販機が見つかりません。", ephemeral=True)
            vm_name = vm.get("name", "名称不明")
            view = VendingMachineCog.VendingMachineDeleteConfirmView(vending_machine_id, vm_name)
            cloned_items = [clone_button(b) for b in view.children if isinstance(b, ui.Button)]
            layout = build_panel_layout("自販機削除確認", f"本当に自販機「{vm_name}」を削除しますか？\n\n**この操作は取り消せません。**\n**すべての商品と在庫データも削除されます。**", color=discord.Color.red(), items=cloned_items, footer=PANEL_DEV_TEXT)
            await send_v2_response(interaction, layout, ephemeral=True)
        except Exception as e:
            await handle_error(interaction, e)

    @app_commands.command(name="自販機パネル更新", description="自販機パネルを更新します")
    @is_allowed()
    @app_commands.autocomplete(vending_machine_id=vending_machine_autocomplete)
    @app_commands.describe(vending_machine_id="更新する自販機", message_link="更新するメッセージのリンク", panel_title="パネルのタイトル", panel_description="パネルの説明文", panel_image="パネルの画像")
    async def vm_update(self, interaction: discord.Interaction, vending_machine_id: str, message_link: str, panel_title: str = None, panel_description: str = None, panel_image: discord.Attachment = None):
        await interaction.response.defer(ephemeral=True)
        try:
            vending_data = load_json(VENDING_DATA_FILE)
            vm = vending_data.get(vending_machine_id)
            if not vm or vm.get("owner_id") != str(interaction.user.id):
                err_layout = build_panel_layout("ERROR", "指定された自販機が見つかりません。", color=discord.Color.red(), footer=PANEL_DEV_TEXT)
                return await send_v2_response(interaction, err_layout, ephemeral=True)
            try:
                link_parts = message_link.replace("https://discord.com/channels/", "").replace("https://discordapp.com/channels/", "")
                guild_id, channel_id, message_id = link_parts.split("/")
                channel = self.bot.get_channel(int(channel_id))
                if not channel:
                    err_layout = build_panel_layout("ERROR", "指定されたチャンネルが見つかりません。", color=discord.Color.red(), footer=PANEL_DEV_TEXT)
                    return await send_v2_response(interaction, err_layout, ephemeral=True)
                message = await channel.fetch_message(int(message_id))
                if message.author.id != self.bot.user.id:
                    err_layout = build_panel_layout("ERROR", "指定されたメッセージはBOTが送信したものではありません。", color=discord.Color.red(), footer=PANEL_DEV_TEXT)
                    return await send_v2_response(interaction, err_layout, ephemeral=True)
            except (ValueError, IndexError):
                err_layout = build_panel_layout("ERROR", "メッセージリンクの形式が正しくありません。", color=discord.Color.red(), footer=PANEL_DEV_TEXT)
                return await send_v2_response(interaction, err_layout, ephemeral=True)

            img_url = panel_image.url if panel_image else None
            layout = build_vending_panel_layout(vending_machine_id, vm, self.bot, panel_title=panel_title, panel_description=panel_description, panel_image_url=img_url)
            await edit_panel_message(message, layout)
            register_panel_message(vending_machine_id, channel.id, message.id, title=panel_title, description=panel_description, image_url=img_url)
            success_layout = build_panel_layout("更新完了", f"自販機「{vm['name']}」のパネルを更新しました。", color=discord.Color.green(), footer=PANEL_DEV_TEXT)
            await send_v2_response(interaction, success_layout, ephemeral=True)
        except Exception as e:
            await handle_error(interaction, e)

    class CouponCopyView(ui.View):
        def __init__(self, coupon_code: str):
            super().__init__(timeout=None)
            self.coupon_code = coupon_code

        @ui.button(label="クーポンコピー", style=discord.ButtonStyle.primary, emoji="📋", custom_id="coupon_copy_btn")
        async def copy_coupon(self, interaction: discord.Interaction, button: ui.Button):
            code = self.coupon_code
            if not code and interaction.message:
                for comp in interaction.message.components:
                    for item in getattr(comp, "children", []):
                        txt = getattr(item, "content", "") or ""
                        m = re.search(r"クーポン:\s*`([^`]+)`", txt)
                        if m:
                            code = m.group(1)
                            break
            if not code:
                return await interaction.response.send_message("クーポンコードを取得できませんでした。", ephemeral=True)
            await interaction.response.send_message(code, ephemeral=True)

    class OrderExchangeView(ui.View):
        def __init__(self, vending_machine_id: str, vm_order_id: str, already_exchanged: bool = False, bot: commands.Bot = None):
            super().__init__(timeout=300)
            self.vending_machine_id = vending_machine_id
            self.vm_order_id = vm_order_id
            self.bot = bot
            if already_exchanged:
                for child in self.children:
                    if isinstance(child, ui.Button):
                        child.disabled = True
                        child.label = "交換済み"

        @ui.button(label="商品交換", style=discord.ButtonStyle.success, emoji="🎟️")
        async def exchange_product(self, interaction: discord.Interaction, button: ui.Button):
            await interaction.response.defer(ephemeral=True)
            try:
                vending_data = load_json(VENDING_DATA_FILE)
                vm = vending_data.get(self.vending_machine_id)
                if not isinstance(vm, dict):
                    return await interaction.followup.send("自販機データが見つかりません。", ephemeral=True)
                orders = vm.setdefault("orders", {})
                order_data = orders.get(self.vm_order_id)
                if not order_data:
                    return await interaction.followup.send("対象の注文データが見つかりません。", ephemeral=True)
                if order_data.get("exchanged_coupon"):
                    return await interaction.followup.send(f"この注文はすでにクーポン ({order_data['exchanged_coupon']}) と交換済みです。", ephemeral=True)

                discount_amount = max(1, int(order_data.get("price", 0) or 0))
                coupon_data = load_coupon_data()
                coupon_code = generate_coupon_code()
                while coupon_code in coupon_data:
                    coupon_code = generate_coupon_code()

                coupon_data[coupon_code] = {
                    "discount": discount_amount, "quantity": 1,
                    "owner_id": str(vm.get("owner_id", BOT_OWNER_ID)),
                    "vending_machine_id": self.vending_machine_id,
                    "product_id": order_data.get("product_id"),
                    "exchanged_from_order": self.vm_order_id,
                    "created_at": str(discord.utils.utcnow())
                }
                save_coupon_data(coupon_data)
                order_data["exchanged_coupon"] = coupon_code
                save_json(VENDING_DATA_FILE, vending_data)

                copy_btn = ui.Button(label="クーポンコピー", style=discord.ButtonStyle.primary, emoji="📋", custom_id=f"coupon_copy_{coupon_code}")
                async def _on_copy_coupon(inter: discord.Interaction):
                    await inter.response.send_message(coupon_code, ephemeral=True)
                copy_btn.callback = _on_copy_coupon

                coupon_layout = build_panel_layout(
                    "create coupon",
                    "商品の交換が受理されたためクーポンをお届けします\n\nクーポンは一度しか使用できないため誤った使い方をしないよう細心の注意を払って使うようお願いいたします",
                    color=discord.Color.green(),
                    fields=[("クーポン", f"`{coupon_code}`"), ("金額", f"```{discount_amount}円引き```"), ("Order ID", f"`{self.vm_order_id}`")],
                    items=[copy_btn], footer=PANEL_DEV_TEXT,
                )
                if interaction.channel:
                    await interaction.channel.send(view=coupon_layout, allowed_mentions=NO_PING)
                button.disabled = True
                button.label = "交換済み"
                try:
                    await interaction.edit_original_response(view=self)
                except Exception:
                    pass
                await interaction.followup.send(f"✅ クーポン {coupon_code}（{discount_amount}円引き）を発行しました。", ephemeral=True)
            except Exception as e:
                await handle_error(interaction, e)

    class DeliveryCopyView(ui.View):
        def __init__(self, product_content: str, vm_order_id: str):
            super().__init__(timeout=None)
            self.product_content = product_content
            self.vm_order_id = vm_order_id

        @ui.button(label="商品コピー", style=discord.ButtonStyle.secondary, emoji="📋", row=0, custom_id="delivery_copy_product")
        async def copy_product(self, interaction: discord.Interaction, button: ui.Button):
            content = self.product_content
            if not content:
                return await interaction.response.send_message("商品内容を取得できませんでした。", ephemeral=True)
            await interaction.response.send_message(content, ephemeral=True)

        @ui.button(label="VM IDコピー", style=discord.ButtonStyle.secondary, emoji="🆔", row=0, custom_id="delivery_copy_vm_id")
        async def copy_vm_id(self, interaction: discord.Interaction, button: ui.Button):
            oid = self.vm_order_id
            if not oid:
                return await interaction.response.send_message("VM Order ID を取得できませんでした。", ephemeral=True)
            await interaction.response.send_message(oid, ephemeral=True)

    class PurchaseMessageDetailSelectView(ui.View):
        def __init__(self, products: list, vending_machine_id: str):
            super().__init__(timeout=300)
            self.add_item(VendingMachineCog.ProductSelectForPurchaseMessageDetail(products, vending_machine_id))

    class ProductSelectForPurchaseMessageDetail(ui.Select):
        def __init__(self, products: list, vending_machine_id: str):
            self.products = products
            self.vending_machine_id = vending_machine_id
            options = [discord.SelectOption(label=p["name"], value=p["product_id"]) for p in products]
            super().__init__(placeholder="購入完了メッセージ詳細を設定する商品を選択...", options=options, custom_id="purchase_message_detail_select")

        async def callback(self, interaction: discord.Interaction):
            product = next((p for p in self.products if p["product_id"] == self.values[0]), None)
            if not product:
                return await interaction.response.send_message("商品が見つかりません。", ephemeral=True)
            await interaction.response.send_modal(VendingMachineCog.PurchaseMessageDetailModal(product, self.vending_machine_id))

    class PurchaseMessageDetailModal(ui.Modal, title="購入完了メッセージ詳細設定"):
        purchase_message_input = ui.TextInput(label="購入完了メッセージ（案内文・任意）", style=discord.TextStyle.long, required=False, max_length=1000)
        product_link_input = ui.TextInput(label="商品リンク（任意）", required=False, max_length=500)
        support_message_input = ui.TextInput(label="サポートメッセージ（任意）", style=discord.TextStyle.long, required=False, max_length=1000)

        def __init__(self, product: dict, vending_machine_id: str):
            super().__init__(timeout=None)
            self.product = product
            self.vending_machine_id = vending_machine_id
            self.purchase_message_input.default = product.get("purchase_message", "")
            self.product_link_input.default = product.get("product_link", "")
            self.support_message_input.default = product.get("support_message", "")

        async def on_submit(self, interaction: discord.Interaction):
            await interaction.response.defer(ephemeral=True)
            vending_data = load_json(VENDING_DATA_FILE)
            vm = vending_data.get(self.vending_machine_id)
            if not vm or vm.get("owner_id") != str(interaction.user.id):
                return await interaction.followup.send("指定された自販機が見つかりません。", ephemeral=True)
            for p in vm.get("products", []):
                if p.get("product_id") == self.product.get("product_id"):
                    p["purchase_message"] = (self.purchase_message_input.value or "").strip()
                    p["product_link"] = (self.product_link_input.value or "").strip()
                    p["support_message"] = (self.support_message_input.value or "").strip()
                    break
            save_json(VENDING_DATA_FILE, vending_data)
            layout = build_panel_layout("購入完了メッセージ詳細を更新しました", None, color=discord.Color.green(), fields=[
                ("自販機", f"```{vm.get('name', '不明')}```"),
                ("商品名", f"```{self.product.get('name', '不明')}```"),
            ], footer=PANEL_DEV_TEXT)
            await send_v2_response(interaction, layout, ephemeral=True)

    class VendingMachineDeleteConfirmView(ui.View):
        def __init__(self, vending_machine_id: str, vm_name: str):
            super().__init__(timeout=300)
            self.vending_machine_id = vending_machine_id
            self.vm_name = vm_name

        @ui.button(label="削除する", style=discord.ButtonStyle.danger)
        async def confirm_delete(self, interaction, button):
            await interaction.response.defer(ephemeral=True)
            vending_data = load_json(VENDING_DATA_FILE)
            vm = vending_data.get(self.vending_machine_id)
            if not vm or vm.get("owner_id") != str(interaction.user.id):
                return await interaction.followup.send("指定された自販機が見つかりません。", ephemeral=True)
            for product in vm.get("products", []):
                stock_file_path = product.get("stock_file")
                if stock_file_path and os.path.exists(stock_file_path):
                    try:
                        os.remove(stock_file_path)
                    except Exception:
                        pass
            del vending_data[self.vending_machine_id]
            save_json(VENDING_DATA_FILE, vending_data)
            layout = build_panel_layout("削除完了", f"自販機「{self.vm_name}」を削除しました。", color=discord.Color.green(), footer=PANEL_DEV_TEXT)
            await send_v2_response(interaction, layout, ephemeral=True)

        @ui.button(label="キャンセル", style=discord.ButtonStyle.secondary)
        async def cancel_delete(self, interaction, button):
            layout = build_panel_layout("キャンセル", "自販機削除をキャンセルしました。", color=discord.Color.blue(), footer=PANEL_DEV_TEXT)
            await send_v2_response(interaction, layout, ephemeral=True)

    class PaymentMethodSelectView(ui.View):
        def __init__(self, vending_machine_id: str, product: dict, bot: commands.Bot):
            super().__init__(timeout=300)
            self.vending_machine_id = vending_machine_id
            self.product = product
            self.bot = bot

        @ui.button(label="PayPayで支払う", style=discord.ButtonStyle.primary)
        async def pay_with_paypay(self, interaction: discord.Interaction, button: ui.Button):
            vending_data = load_json(VENDING_DATA_FILE)
            vm = vending_data.get(self.vending_machine_id, {})
            current_product = next((p for p in vm.get("products", []) if p.get("product_id") == self.product.get("product_id")), self.product)
            await interaction.response.send_modal(VendingMachineCog.CouponModal(self.vending_machine_id, current_product, self.bot))

    class CouponModal(ui.Modal, title="購入情報入力"):
        def __init__(self, vending_machine_id: str, product: dict, bot: commands.Bot):
            super().__init__()
            self.vending_machine_id = vending_machine_id
            self.product = product
            self.bot = bot
            self.quantity_input = ui.TextInput(label="購入数", placeholder="1", default="1", required=True, max_length=5)
            self.add_item(self.quantity_input)
            self.coupon_input = ui.TextInput(label="クーポンコード", placeholder="あればクーポンコードを入力", required=False, max_length=50)
            self.add_item(self.coupon_input)

        async def on_submit(self, interaction):
            await interaction.response.defer(ephemeral=True)
            try:
                quantity = 1 if self.product.get('infinite_stock') else int(self.quantity_input.value)
                if quantity <= 0:
                    return await interaction.followup.send("購入数は1以上で入力してください。", ephemeral=True)
                effective_max = get_product_effective_max_order(self.product)
                if effective_max is not None and quantity > effective_max:
                    return await interaction.followup.send(f"最大注文数（{effective_max}個）を超えています。", ephemeral=True)
            except ValueError:
                return await interaction.followup.send("購入数には整数を入力してください。", ephemeral=True)

            coupon_code = self.coupon_input.value.strip() if self.coupon_input.value else None
            discount = 0
            if coupon_code:
                coupon_data = load_coupon_data()
                if coupon_code not in coupon_data:
                    return await interaction.followup.send("無効なクーポンコードです。", ephemeral=True)
                coupon_info = coupon_data[coupon_code]
                if coupon_info.get("vending_machine_id") != self.vending_machine_id:
                    return await interaction.followup.send("このクーポンコードはこの自販機では使用できません。", ephemeral=True)
                target_pid = coupon_info.get("product_id")
                if target_pid and target_pid != self.product.get("product_id"):
                    return await interaction.followup.send("このクーポンコードは選択された商品では使用できません。", ephemeral=True)
                if int(coupon_info.get("quantity", 1) or 1) <= 0:
                    return await interaction.followup.send("このクーポンコードは利用上限に達しています。", ephemeral=True)
                discount = coupon_info.get("discount", 0)

            product_price = self.product.get('price', 0)
            final_price = max(0, product_price * quantity - discount * quantity)
            qty_text = "1個" if self.product.get('infinite_stock') else f"{quantity}個"
            price_text = (
                f"```{product_price}円 × {quantity}個 - {discount}円 × {quantity}個 = {final_price}円```"
                if discount > 0 else f"```{final_price}円```"
            )
            confirm_view = VendingMachineCog.PurchaseConfirmView(self.vending_machine_id, self.product, quantity, final_price, self.bot, coupon_code=coupon_code)
            cloned_items = [clone_button(b) for b in confirm_view.children if isinstance(b, ui.Button)]
            layout = build_panel_layout("購入確認", None, color=discord.Color.blue(), fields=[
                ("商品名", f"```{self.product['name']}```"), ("個数", f"```{qty_text}```"), ("金額", price_text),
            ], items=cloned_items, footer=PANEL_DEV_TEXT)
            await send_v2_response(interaction, layout, ephemeral=True)

    class PurchaseConfirmView(ui.View):
        def __init__(self, vending_machine_id: str, product: dict, quantity: int, final_price: int, bot: commands.Bot, coupon_code: str = None):
            super().__init__(timeout=300)
            self.vending_machine_id = vending_machine_id
            self.product = product
            self.quantity = quantity
            self.final_price = final_price
            self.bot = bot
            self.coupon_code = coupon_code
            self.processing = False
            self.completed = False

        @ui.button(label="購入確定", style=discord.ButtonStyle.green)
        async def confirm_purchase(self, interaction, button):
            if self.processing or self.completed:
                # 二重クリック時はエラーメッセージだけでなく、元の購入確定ボタンも無効化する。
                if self.completed:
                    button.disabled = True
                    button.label = "購入済み"
                    button.style = discord.ButtonStyle.secondary
                    try:
                        if interaction.message and button.view:
                            await interaction.message.edit(view=button.view)
                    except discord.HTTPException:
                        pass
                await interaction.response.send_message(
                    "この購入は処理中、または既に確定しています。二重購入はできません。",
                    ephemeral=True,
                )
                return
            if self.final_price == 0:
                await self.process_purchase(
                    interaction, None, confirm_button=button,
                    origin_message=interaction.message, origin_view=button.view,
                )
            else:
                await interaction.response.send_modal(VendingMachineCog.PayPayModal(
                    self.vending_machine_id, self.product, self.quantity,
                    self.final_price, self.bot, coupon_code=self.coupon_code,
                    purchase_view=self, confirm_button=button,
                    origin_message=interaction.message, origin_view=button.view,
                ))

        async def process_purchase(
            self, interaction, pay_link, *, confirm_button=None,
            origin_message=None, origin_view=None,
        ):
            if self.processing or self.completed:
                if interaction.response.is_done():
                    await interaction.followup.send(
                        "この購入は既に処理中、または確定済みです。", ephemeral=True
                    )
                else:
                    await interaction.response.send_message(
                        "この購入は既に処理中、または確定済みです。", ephemeral=True
                    )
                return
            self.processing = True
            if not interaction.response.is_done():
                await interaction.response.defer(ephemeral=True)
            try:
                extracted_link = extract_paypay_link(pay_link) if pay_link else None
                if pay_link and not extracted_link:
                    return await interaction.followup.send("有効なPayPayリンクが見つかりませんでした。", ephemeral=True)
                pay_link = extracted_link

                vending_data = load_json(VENDING_DATA_FILE)
                vm = vending_data.get(self.vending_machine_id)
                if not vm or not isinstance(vm, dict):
                    return await interaction.followup.send("この自販機は削除されているか、データが不正です。", ephemeral=True)

                current_product = next((p for p in vm.get("products", []) if p.get("product_id") == self.product.get("product_id")), self.product)
                effective_max = get_product_effective_max_order(current_product)
                if effective_max is not None and self.quantity > effective_max:
                    return await interaction.followup.send(f"最大注文数（{effective_max}個）を超えています。", ephemeral=True)

                received_paypay_uid = None
                updated_rr_weights = None

                if self.final_price > 0:
                    payment_info = await paypayu.check_link(pay_link)
                    if not payment_info:
                        return await interaction.followup.send("有効なPayPayリンクを入力してください。", ephemeral=True)
                    total_payment_amount = payment_info.get("payload", {}).get("message", {}).get("data", {}).get("amount")
                    if total_payment_amount < self.final_price:
                        return await interaction.followup.send(f"金額が不足しています。\n必要な金額: {self.final_price}円\nあなたの支払額: {total_payment_amount}円", ephemeral=True)

                    target_guild = interaction.guild
                    if target_guild is None:
                        split_gid = (vm.get("payout_settings") or {}).get("guild_id")
                        if split_gid:
                            target_guild = self.bot.get_guild(int(split_gid))
                    server_paypay = await get_server_paypay_accounts(target_guild) if target_guild else load_paypay_data()
                    candidates, updated_rr_weights = select_payout_candidates(vm, self.final_price, server_paypay)
                    if not candidates:
                        return await interaction.followup.send("販売者のPayPayアカウントが設定されていないか、このサーバーに存在しません。", ephemeral=True)

                    result = False
                    for candidate in candidates:
                        cand_uid = str(candidate.get("paypay_user_id", ""))
                        owner_credentials = server_paypay.get(cand_uid)
                        if not owner_credentials:
                            continue
                        try:
                            res = await paypayu.link_rev(pay_link, owner_credentials["phone"], owner_credentials["password"], owner_credentials["uuid"])
                        except Exception:
                            res = False
                        if res is False:
                            try:
                                if await paypayu.login(owner_credentials["phone"], owner_credentials["password"], owner_credentials["uuid"]):
                                    res = await paypayu.link_rev(pay_link, owner_credentials["phone"], owner_credentials["password"], owner_credentials["uuid"])
                            except Exception:
                                pass
                        if res is True:
                            result = True
                            received_paypay_uid = cand_uid
                            break
                    if result is not True:
                        return await interaction.followup.send("PayPay決済の処理に失敗しました。", ephemeral=True)

                if current_product.get("infinite_stock"):
                    purchased_content_text = format_stock_items_csv(current_product.get("infinite_content", ""))
                else:
                    with open(current_product["stock_file"], "r+", encoding="utf-8") as file:
                        items = [item.strip() for item in re.split(r"[\r\n,、]+", file.read()) if item.strip()]
                        if len(items) < self.quantity:
                            return await interaction.followup.send(f"在庫が不足しています。\n必要数: {self.quantity}個\n現在の在庫: {len(items)}個", ephemeral=True)
                        purchased_items = items[:self.quantity]
                        file.seek(0)
                        file.truncate()
                        file.write(",".join(items[self.quantity:]))
                    purchased_content_text = ",".join(purchased_items)

                if self.coupon_code:
                    coupon_data = load_coupon_data()
                    if self.coupon_code in coupon_data:
                        rem = int(coupon_data[self.coupon_code].get("quantity", 1) or 1) - 1
                        if rem <= 0:
                            del coupon_data[self.coupon_code]
                        else:
                            coupon_data[self.coupon_code]["quantity"] = rem
                        save_coupon_data(coupon_data)

                purchased_content_display = purchased_content_text or "なし"
                vm_order_id = generate_vm_order_id()
                payment_method = "無料クーポン" if self.final_price == 0 else "PayPay"
                price_display = "0円" if self.final_price == 0 else f"{self.final_price}円"
                jst = pytz.timezone("Asia/Tokyo")
                now_jst = datetime.datetime.now(jst)
                formatted_time = now_jst.strftime("%Y/%m/%d %H:%M")
                formatted_detail_time = now_jst.strftime("%Y/%m/%d %H:%M:%S(JST)")

                # Persist the order BEFORE asking for a Vouch, so the Vouch form
                # can verify the buyer and later deliver the exact purchased stock.
                vending_data = load_json(VENDING_DATA_FILE)
                if self.vending_machine_id in vending_data and isinstance(vending_data[self.vending_machine_id], dict):
                    vm_ref = vending_data[self.vending_machine_id]
                    if updated_rr_weights is not None and isinstance(vm_ref.get("payout_settings"), dict):
                        vm_ref["payout_settings"]["rr_weights"] = updated_rr_weights
                    order_record = {
                        "vm_order_id": vm_order_id,
                        "user_id": str(interaction.user.id),
                        "guild_id": interaction.guild.id if interaction.guild else None,
                        "product_id": current_product.get("product_id"),
                        "product_name": current_product.get("name"),
                        "quantity": self.quantity,
                        "price": self.final_price,
                        "content": purchased_content_text,
                        "created_at": formatted_detail_time,
                        "exchanged_coupon": None,
                        "received_by_paypay_user_id": received_paypay_uid,
                        "vouch_submitted": False,
                        "vouch_message_id": None,
                        "delivery_status": "awaiting_vouch",
                        "delivered_at": None,
                        "purchase_message_id": None,
                        "purchase_message_channel_id": None,
                        "purchase_message_guild_id": interaction.guild.id if interaction.guild else None,
                        "purchase_message_text": current_product.get("purchase_message") or "",
                        "product_link": current_product.get("product_link") or "",
                        "support_message": current_product.get("support_message") or "",
                        "payment_method": payment_method,
                        "price_display": price_display,
                    }
                    vm_ref.setdefault("orders", {})[vm_order_id] = order_record
                    for i, p in enumerate(vm_ref.get("products", [])):
                        if p.get("product_id") == current_product.get("product_id"):
                            vm_ref["products"][i]["sales_count"] = int(p.get("sales_count", 0) or 0) + self.quantity
                            break
                    save_json(VENDING_DATA_FILE, vending_data)

                # Stock and order are now committed. Disable the ephemeral
                # confirmation immediately so it cannot withdraw stock twice.
                self.completed = True
                if confirm_button is not None:
                    confirm_button.disabled = True
                    confirm_button.label = "購入済み"
                    confirm_button.style = discord.ButtonStyle.secondary
                if origin_message is not None and origin_view is not None:
                    try:
                        await origin_message.edit(view=origin_view)
                    except discord.HTTPException:
                        pass

                # 購入案内カードは購入者のDMにのみ送信する。
                # 実績チャンネルには購入案内を投稿せず、購入者が実績を投稿する場所としてのみ使用する。
                vouch_settings = load_purchase_vouch_channels()
                vouch_channel_id = (
                    vouch_settings.get(str(interaction.guild.id))
                    if interaction.guild else None
                )
                vouch_channel = (
                    self.bot.get_channel(int(vouch_channel_id))
                    if vouch_channel_id else None
                )
                channel_url = (
                    f"https://discord.com/channels/{interaction.guild.id}/{vouch_channel.id}"
                    if interaction.guild and isinstance(vouch_channel, discord.TextChannel)
                    else None
                )

                def build_purchase_notice_layout(*, channel_url=None, missing_channel=False):
                    notice_text = "実績を記入し商品を受け取ってください"
                    if missing_channel:
                        notice_text += "\n\n実績チャンネルが未設定です。サーバー管理者に設定を依頼してください。"
                    notice_items = []
                    if channel_url:
                        notice_items.append(ui.Button(
                            label="商品を受け取る",
                            style=discord.ButtonStyle.link,
                            url=channel_url,
                            emoji="📦",
                        ))
                    return build_panel_layout(
                        "購入ありがとうございます。",
                        notice_text,
                        color=discord.Color.blurple(),
                        fields=[
                            ("商品", f"{self.quantity}×{current_product['name']}"),
                            ("Order ID", f"`{vm_order_id}`"),
                            ("購入日時", formatted_time),
                        ],
                        items=notice_items,
                        footer=None,
                        include_dev_footer=False,
                    )

                try:
                    dm_message = await interaction.user.send(
                        view=build_purchase_notice_layout(
                            channel_url=channel_url,
                            missing_channel=not bool(channel_url),
                        ),
                        allowed_mentions=NO_PING,
                    )
                    vending_data = load_json(VENDING_DATA_FILE)
                    order_ref = vending_data.get(self.vending_machine_id, {}).get("orders", {}).get(vm_order_id)
                    if isinstance(order_ref, dict):
                        order_ref["purchase_dm_message_id"] = dm_message.id
                        # Legacy channel-post fields remain empty: purchase cards are DM-only.
                        order_ref["purchase_message_id"] = None
                        order_ref["purchase_message_channel_id"] = None
                        save_json(VENDING_DATA_FILE, vending_data)
                except discord.Forbidden:
                    await interaction.followup.send(
                        "購入案内のDMを送信できませんでした。DMを受信できる設定にして、管理者に連絡してください。商品はまだ配達されていません。",
                        ephemeral=True,
                    )
                except discord.HTTPException as e:
                    await interaction.followup.send(
                        f"購入案内のDM送信に失敗しました。管理者に連絡してください。 ({e})",
                        ephemeral=True,
                    )

                await interaction.followup.send(
                    "購入を受け付けました。\n"
                    f"Order ID: `{vm_order_id}`\n"
                    "商品はまだ配達されていません。実績記入パネルからこのOrder IDで実績を投稿してください。\n"
                    "実績投稿が成功した後にのみ、商品をDMでお届けします。\n"
                    "※ 実績チャンネルが未設定の場合は、管理者に /購入後実績チャンネル の設定を依頼してください。",
                    ephemeral=True,
                )

                # 注文確定後は成功・DM失敗のどの分岐でも購入確定ボタンを押せなくする。
                self.completed = True
                if confirm_button is not None:
                    confirm_button.disabled = True
                    confirm_button.label = "購入済み"
                    confirm_button.style = discord.ButtonStyle.secondary
                if origin_message is not None and origin_view is not None:
                    try:
                        await origin_message.edit(view=origin_view)
                    except discord.HTTPException:
                        pass

                # Save order record and sales stats before refreshing panels.
                await refresh_vending_panels(self.bot, self.vending_machine_id)


                try:
                    if interaction.guild:
                        role_info = load_role_assignment_data().get(self.vending_machine_id)
                        if role_info and role_info.get("guild_id") == interaction.guild.id:
                            role = interaction.guild.get_role(int(role_info.get("role_id")))
                            if role and role not in interaction.user.roles:
                                await interaction.user.add_roles(role)
                except Exception:
                    pass

                if vm.get("log_channel_id"):
                    try:
                        log_channel = self.bot.get_channel(int(vm["log_channel_id"]))
                        if log_channel:
                            guild_name_log = interaction.guild.name if interaction.guild else "DM"
                            log_layout = build_panel_layout("購入ログ", None, color=discord.Color.green(), fields=[
                                ("VM Order ID", f"`{vm_order_id}`"),
                                ("商品名 / 購入数", f"```{current_product['name']} / {self.quantity}個```"),
                                ("購入サーバー", f"```{guild_name_log}```"),
                                ("購入者", f"{interaction.user.mention}({interaction.user.id})"),
                            ], footer=PANEL_DEV_TEXT)
                            await log_channel.send(view=log_layout, allowed_mentions=PING_USERS_ROLES)
                    except Exception:
                        pass
            except Exception as e:
                self.processing = False
                await handle_error(interaction, e)
            finally:
                if not self.completed:
                    self.processing = False

    class PayPayModal(ui.Modal, title="PayPay決済"):
        def __init__(self, vending_machine_id: str, product: dict, quantity: int, final_price: int, bot: commands.Bot, coupon_code: str = None, purchase_view=None, confirm_button=None, origin_message=None, origin_view=None):
            super().__init__()
            self.vending_machine_id = vending_machine_id
            self.product = product
            self.quantity = quantity
            self.final_price = final_price
            self.bot = bot
            self.coupon_code = coupon_code
            self.purchase_view = purchase_view
            self.confirm_button = confirm_button
            self.origin_message = origin_message
            self.origin_view = origin_view
            self.paypay_input = ui.TextInput(label="PayPayリンク", placeholder="https://pay.paypay.ne.jp/...", required=True)
            self.add_item(self.paypay_input)

        async def on_submit(self, interaction):
            await interaction.response.defer(ephemeral=True)
            confirm_view = self.purchase_view or VendingMachineCog.PurchaseConfirmView(
                self.vending_machine_id, self.product, self.quantity,
                self.final_price, self.bot, coupon_code=self.coupon_code
            )
            await confirm_view.process_purchase(
                interaction, self.paypay_input.value,
                confirm_button=self.confirm_button,
                origin_message=self.origin_message,
                origin_view=self.origin_view,
            )

    class ProductSelect(ui.Select):
        def __init__(self, vending_machine_id: str, bot: commands.Bot):
            self.vending_machine_id = vending_machine_id
            self.bot = bot
            vm = load_json(VENDING_DATA_FILE).get(vending_machine_id, {})
            products = vm.get("products", [])
            options = []
            for product in products:
                max_order_display = get_product_max_order_display(product)
                desc = (
                    f"値段: {product['price']}円 | 在庫数: ∞個 | 最大注文数: {max_order_display}"
                    if product.get("infinite_stock")
                    else f"値段: {product['price']}円 | 在庫数: {get_product_stock_count(product)}個 | 最大注文数: {max_order_display}"
                )
                options.append(discord.SelectOption(label=product["name"], value=product["product_id"], description=desc[:100], emoji=product.get("emoji")))
            if not options:
                options.append(discord.SelectOption(label="商品なし", value="none", description="現在販売中の商品はありません"))
            super().__init__(placeholder="商品を選択する", options=options, custom_id=f"product_select_{vending_machine_id}")

        async def callback(self, interaction):
            if self.values[0] == "none":
                return await interaction.response.send_message("現在販売中の商品はありません。", ephemeral=True)
            await interaction.response.defer(ephemeral=True)
            vm = load_json(VENDING_DATA_FILE).get(self.vending_machine_id, {})
            product = next((p for p in vm.get("products", []) if p["product_id"] == self.values[0]), None)
            if not product:
                return await interaction.followup.send("商品が見つかりません。", ephemeral=True)
            if not product.get("infinite_stock") and get_product_stock_count(product) <= 0:
                return await send_v2_response(interaction, build_panel_layout("在庫不足", f"現在 {product['name']}の在庫が不足しています。", color=discord.Color.orange(), footer=PANEL_DEV_TEXT), ephemeral=True)
            payment_view = VendingMachineCog.PaymentMethodSelectView(self.vending_machine_id, product, self.bot)
            cloned_buttons = [clone_button(b) for b in payment_view.children if isinstance(b, ui.Button)]
            payment_layout = build_panel_layout("お支払い", f"**{product['name']}**\n購入種別: 個人購入\n単価: ```{product.get('price', 0)}円```", color=discord.Color.blurple(), items=cloned_buttons, footer=PANEL_DEV_TEXT)
            await send_v2_response(interaction, payment_layout, ephemeral=True)

    class PurchaseButton(ui.Button):
        def __init__(self, vending_machine_id: str, bot: commands.Bot):
            super().__init__(label="購入する", style=discord.ButtonStyle.green, emoji="🛒", custom_id=f"purchase_{vending_machine_id}")
            self.vending_machine_id = vending_machine_id
            self.bot = bot

        async def callback(self, interaction):
            await interaction.response.defer(ephemeral=True)
            select_item = VendingMachineCog.ProductSelect(self.vending_machine_id, self.bot)
            await send_v2_response(interaction, build_panel_layout("購入する商品を選択してください。", "下のメニューから購入したい商品を選択すると、お支払い画面へ進みます。", color=discord.Color.green(), items=[clone_select(select_item)], footer=PANEL_DEV_TEXT), ephemeral=True)

    class ProductSelectView(ui.View):
        def __init__(self, vending_machine_id: str, bot: commands.Bot):
            super().__init__(timeout=None)
            self.add_item(VendingMachineCog.ProductSelect(vending_machine_id, bot))

    class StockCheckButton(ui.Button):
        def __init__(self, vending_machine_id: str):
            super().__init__(label="販売数確認", style=discord.ButtonStyle.primary, emoji="📊", custom_id=f"check_stock_{vending_machine_id}")
            self.vending_machine_id = vending_machine_id

        async def callback(self, interaction):
            await interaction.response.defer(ephemeral=True)
            vm = load_json(VENDING_DATA_FILE).get(self.vending_machine_id, {})
            if not vm:
                return await send_v2_response(interaction, build_panel_layout("エラー", "この自販機は削除されているか、存在しません。", color=discord.Color.red(), footer=PANEL_DEV_TEXT), ephemeral=True)
            await check_sales(interaction, vm.get("products", []))

    class GuideProductSelect(ui.Select):
        def __init__(self, vending_machine_id: str, products: list):
            self.vending_machine_id = vending_machine_id
            self.products = products
            options = [
                discord.SelectOption(
                    label=p.get("name", "商品名未設定")[:100],
                    value=p["product_id"],
                    description=("使い方・規約あり" if (p.get("guide_terms") or "").strip() else "未登録"),
                    emoji=p.get("emoji"),
                )
                for p in products
            ][:25]
            super().__init__(placeholder="使い方・規約を見る商品を選択...", options=options, custom_id=f"guide_select_{vending_machine_id}")

        async def callback(self, interaction: discord.Interaction):
            vending_data = load_json(VENDING_DATA_FILE)
            vm = vending_data.get(self.vending_machine_id, {})
            product = next((p for p in vm.get("products", []) if p.get("product_id") == self.values[0]), None)
            if not product:
                return await interaction.response.send_message("商品が見つかりません。", ephemeral=True)
            layout = build_guide_detail_layout(self.vending_machine_id, vm.get("name", "自販機"), product, page_index=0)
            await interaction.response.edit_message(view=layout)

    class GuideButton(ui.Button):
        def __init__(self, vending_machine_id: str):
            super().__init__(label="使い方・規約", style=discord.ButtonStyle.secondary, emoji="📋", custom_id=f"guide_btn_{vending_machine_id}")
            self.vending_machine_id = vending_machine_id

        async def callback(self, interaction: discord.Interaction):
            await interaction.response.defer(ephemeral=True)
            vm = load_json(VENDING_DATA_FILE).get(self.vending_machine_id, {})
            if not vm:
                return await send_v2_response(interaction, build_panel_layout("エラー", "この自販機は削除されているか、存在しません。", color=discord.Color.red(), footer=PANEL_DEV_TEXT), ephemeral=True)
            products = vm.get("products", [])
            if not products:
                return await send_v2_response(interaction, build_panel_layout("使い方・規約", "この自販機には商品が登録されていません。", color=discord.Color.blurple(), footer=PANEL_DEV_TEXT), ephemeral=True)
            select_item = VendingMachineCog.GuideProductSelect(self.vending_machine_id, products)
            layout = build_panel_layout("使い方・規約", f"自販機「{vm.get('name', '自販機')}」の商品を選択してください。", color=discord.Color.blurple(), items=[clone_select(select_item)], footer=PANEL_DEV_TEXT)
            await send_v2_response(interaction, layout, ephemeral=True)

    class VendingMachineView(ui.View):
        def __init__(self, vending_machine_id: str, bot: commands.Bot):
            super().__init__(timeout=None)
            self.vending_machine_id = vending_machine_id
            self.add_item(VendingMachineCog.PurchaseButton(vending_machine_id, bot))
            self.add_item(VendingMachineCog.StockCheckButton(vending_machine_id))
            self.add_item(VendingMachineCog.GuideButton(vending_machine_id))

    class ProductSelectViewForStock(ui.View):
        def __init__(self, products: list, attachment: discord.Attachment = None, stock_type: str = "finite", bot: commands.Bot = None):
            super().__init__(timeout=None)
            self.add_item(VendingMachineCog.ProductSelectForStock(products, attachment, stock_type, bot=bot))

    class ProductSelectForStock(ui.Select):
        def __init__(self, products: list, attachment: discord.Attachment = None, stock_type: str = "finite", bot: commands.Bot = None):
            self.products = products
            self.attachment = attachment
            self.stock_type = stock_type
            self.bot = bot
            options = [discord.SelectOption(label=p["name"], value=p["product_id"]) for p in products]
            super().__init__(placeholder="在庫を追加する商品を選択...", options=options, custom_id="stock_add_select")

        def _find_vm_id_for_product(self, product_id: str) -> str | None:
            for vm_id, vm_data in load_json(VENDING_DATA_FILE).items():
                if isinstance(vm_data, dict) and any(p.get("product_id") == product_id for p in vm_data.get("products", [])):
                    return vm_id
            return None

        async def callback(self, interaction):
            product = next((p for p in self.products if p["product_id"] == self.values[0]), None)
            if not product:
                return await interaction.response.send_message("商品が見つかりません。", ephemeral=True)
            vm_id = self._find_vm_id_for_product(product["product_id"])

            if self.stock_type == "infinite":
                if self.attachment:
                    await interaction.response.defer(ephemeral=True)
                    infinite_content = format_stock_items_csv((await self.attachment.read()).decode("utf-8"))
                    vending_data = load_json(VENDING_DATA_FILE)
                    for vm_data in vending_data.values():
                        for i, p in enumerate(vm_data.get("products", [])):
                            if p["product_id"] == product["product_id"]:
                                vm_data["products"][i]["infinite_stock"] = True
                                vm_data["products"][i]["infinite_content"] = infinite_content
                                break
                    save_json(VENDING_DATA_FILE, vending_data)
                    if vm_id and self.bot:
                        await refresh_vending_panels(self.bot, vm_id)
                    await interaction.followup.send(f"商品「{product['name']}」を無限在庫に設定しました。", ephemeral=True)
                else:
                    await interaction.response.send_modal(VendingMachineCog.InfiniteStockModal(product, bot=self.bot, vending_machine_id=vm_id))
            else:
                if self.attachment:
                    await interaction.response.defer(ephemeral=True)
                    csv_text = format_stock_items_csv((await self.attachment.read()).decode("utf-8"))
                    new_stock_items = [item for item in csv_text.split(",") if item]
                    with open(product["stock_file"], "r+", encoding="utf-8") as f:
                        existing_csv = format_stock_items_csv(f.read())
                        combined_items = [x for x in existing_csv.split(",") if x] + new_stock_items
                        f.seek(0)
                        f.truncate()
                        f.write(",".join(combined_items))
                    if vm_id and self.bot:
                        await refresh_vending_panels(self.bot, vm_id)
                    await interaction.followup.send(f"商品「{product['name']}」に`{len(new_stock_items)}`個の在庫を追加しました。", ephemeral=True)
                    await send_stock_notification_embed(interaction, vm_id, product, len(new_stock_items))
                else:
                    await interaction.response.send_modal(VendingMachineCog.StockAddModal(product, bot=self.bot, vending_machine_id=vm_id))

    class StockAddModal(ui.Modal, title="在庫追加"):
        def __init__(self, product: dict, bot: commands.Bot = None, vending_machine_id: str = None):
            super().__init__(timeout=None)
            self.product = product
            self.bot = bot
            self.vending_machine_id = vending_machine_id

        stock_input = ui.TextInput(label="在庫内容（改行または,区切りで入力）", style=discord.TextStyle.long, required=True)

        async def on_submit(self, interaction):
            await interaction.response.defer(ephemeral=True)
            csv_text = format_stock_items_csv(self.stock_input.value)
            new_stock_items = [item for item in csv_text.split(",") if item]
            with open(self.product["stock_file"], "r+", encoding="utf-8") as f:
                existing_csv = format_stock_items_csv(f.read())
                combined_items = [x for x in existing_csv.split(",") if x] + new_stock_items
                f.seek(0)
                f.truncate()
                f.write(",".join(combined_items))

            vm_id = self.vending_machine_id
            if not vm_id:
                for v_id, vm_data in load_json(VENDING_DATA_FILE).items():
                    if isinstance(vm_data, dict) and any(p.get("product_id") == self.product["product_id"] for p in vm_data.get("products", [])):
                        vm_id = v_id
                        break
            if vm_id and self.bot:
                await refresh_vending_panels(self.bot, vm_id)
            await interaction.followup.send(f"商品「{self.product['name']}」に`{len(new_stock_items)}`個の在庫を追加しました。", ephemeral=True)
            await send_stock_notification_embed(interaction, vm_id, self.product, len(new_stock_items))

    class InfiniteStockModal(ui.Modal, title="無限在庫設定"):
        def __init__(self, product: dict, bot: commands.Bot = None, vending_machine_id: str = None):
            super().__init__(timeout=None)
            self.product = product
            self.bot = bot
            self.vending_machine_id = vending_machine_id

        stock_input = ui.TextInput(label="無限在庫内容", style=discord.TextStyle.long, required=True)

        async def on_submit(self, interaction: discord.Interaction):
            await interaction.response.defer(ephemeral=True)
            infinite_content = format_stock_items_csv(self.stock_input.value)
            vending_data = load_json(VENDING_DATA_FILE)
            target_vm_id = self.vending_machine_id
            for vm_id, vm_data in vending_data.items():
                for i, p in enumerate(vm_data.get("products", [])):
                    if p["product_id"] == self.product["product_id"]:
                        vm_data["products"][i]["infinite_stock"] = True
                        vm_data["products"][i]["infinite_content"] = infinite_content
                        target_vm_id = vm_id
                        break
            save_json(VENDING_DATA_FILE, vending_data)
            if target_vm_id and self.bot:
                await refresh_vending_panels(self.bot, target_vm_id)
            await interaction.followup.send(f"商品「{self.product['name']}」を無限在庫に設定しました。", ephemeral=True)

    class WithdrawStockView(ui.View):
        def __init__(self, products: list, quantity: int, bot: commands.Bot = None):
            super().__init__(timeout=None)
            self.add_item(VendingMachineCog.ProductSelectForWithdraw(products, quantity, bot=bot))

    class ProductSelectForWithdraw(ui.Select):
        def __init__(self, products: list, quantity: int, bot: commands.Bot = None):
            self.products = products
            self.quantity = quantity
            self.bot = bot
            options = [discord.SelectOption(label=p["name"], value=p["product_id"]) for p in products]
            super().__init__(placeholder="在庫を引き出す商品を選択...", options=options, custom_id="withdraw_select")

        async def callback(self, interaction: discord.Interaction):
            await interaction.response.defer(ephemeral=True)
            product = next((p for p in self.products if p["product_id"] == self.values[0]), None)
            if not product:
                return await interaction.followup.send("商品が見つかりません。", ephemeral=True)
            vending_data = load_json(VENDING_DATA_FILE)
            target_vm_id = next((vm_id for vm_id, vm_data in vending_data.items() if isinstance(vm_data, dict) and any(p.get("product_id") == product["product_id"] for p in vm_data.get("products", []))), None)

            if product.get("infinite_stock"):
                withdrawn_content = ""
                for vm_data in vending_data.values():
                    for i, p in enumerate(vm_data.get("products", [])):
                        if p["product_id"] == product["product_id"]:
                            formatted_inf = format_stock_items_csv(p.get("infinite_content", ""))
                            withdrawn_content = f"```{formatted_inf}```" if formatted_inf else "```なし```"
                            vm_data["products"][i]["infinite_stock"] = False
                            vm_data["products"][i]["infinite_content"] = None
                            break
                save_json(VENDING_DATA_FILE, vending_data)
                if target_vm_id and self.bot:
                    await refresh_vending_panels(self.bot, target_vm_id)
                await send_v2_response(interaction, build_panel_layout("無限在庫解除完了", f"**商品:** `{product['name']}`", color=discord.Color.green(), fields=[("引き出した無限在庫", withdrawn_content)], footer=PANEL_DEV_TEXT), ephemeral=True)
            else:
                with open(product["stock_file"], "r+", encoding="utf-8") as file:
                    items = [x for x in format_stock_items_csv(file.read()).split(",") if x]
                    if len(items) < self.quantity:
                        return await interaction.followup.send(f"在庫が不足しています。\n引出希望数: {self.quantity}個\n現在の在庫: {len(items)}個", ephemeral=True)
                    withdrawn_items = items[:self.quantity]
                    file.seek(0)
                    file.truncate()
                    file.write(",".join(items[self.quantity:]))
                if target_vm_id and self.bot:
                    await refresh_vending_panels(self.bot, target_vm_id)
                await send_v2_response(interaction, build_panel_layout("在庫引出完了", f"**商品:** `{product['name']}`\n**引出数量:** `{self.quantity}`個", color=discord.Color.green(), fields=[("引き出した在庫", f"```{','.join(withdrawn_items)}```")], footer=PANEL_DEV_TEXT), ephemeral=True)

    class ContentView(ui.View):
        def __init__(self, products: list):
            super().__init__(timeout=None)
            self.add_item(VendingMachineCog.ProductSelectForContent(products))

    class ProductSelectForContent(ui.Select):
        def __init__(self, products: list):
            self.products = products
            options = [discord.SelectOption(label=p["name"], value=p["product_id"]) for p in products]
            super().__init__(placeholder="在庫内容を確認する商品を選択...", options=options, custom_id="content_select")

        async def callback(self, interaction: discord.Interaction):
            await interaction.response.defer(ephemeral=True)
            product = next((p for p in self.products if p["product_id"] == self.values[0]), None)
            if not product:
                return await interaction.followup.send("商品が見つかりません。", ephemeral=True)
            if product.get("infinite_stock"):
                content = format_stock_items_csv(product.get("infinite_content", ""))
                await send_v2_response(interaction, build_panel_layout("在庫内容", f"**商品:** `{product['name']}`\n**在庫数:** `∞`個", color=discord.Color.blue(), fields=[("無限在庫内容", f"```{content}```" if content else "```在庫がありません```")], footer=PANEL_DEV_TEXT), ephemeral=True)
            else:
                with open(product["stock_file"], "r", encoding="utf-8") as file:
                    content = format_stock_items_csv(file.read())
                items = [x for x in content.split(",") if x] if content else []
                await send_v2_response(interaction, build_panel_layout("在庫内容", f"**商品:** `{product['name']}`\n**在庫数:** `{len(items)}`個", color=discord.Color.blue(), fields=[("在庫内容", f"```{content}```" if items else "```在庫がありません```")], footer=PANEL_DEV_TEXT), ephemeral=True)

    class ProductSelectForDelete(ui.Select):
        def __init__(self, products: list, bot: commands.Bot = None):
            self.products = products
            self.bot = bot
            options = [discord.SelectOption(label=p["name"], value=p["product_id"]) for p in products]
            super().__init__(placeholder="削除する商品を選択...", options=options, custom_id="delete_select")

        async def callback(self, interaction: discord.Interaction):
            await interaction.response.defer(ephemeral=True)
            product = next((p for p in self.products if p["product_id"] == self.values[0]), None)
            if not product:
                return await interaction.followup.send("商品が見つかりません。", ephemeral=True)
            confirm_view = VendingMachineCog.DeleteConfirmView(product, bot=self.bot)
            cloned_buttons = [clone_button(b) for b in confirm_view.children if isinstance(b, ui.Button)]
            await send_v2_response(interaction, build_panel_layout("商品削除確認", f"本当に商品「{product['name']}」を削除しますか？\n\n**この操作は取り消せません。**", color=discord.Color.red(), items=cloned_buttons, footer=PANEL_DEV_TEXT), ephemeral=True)

    class DeleteConfirmView(ui.View):
        def __init__(self, product: dict, bot: commands.Bot = None):
            super().__init__(timeout=None)
            self.product = product
            self.bot = bot

        @ui.button(label="削除する", style=discord.ButtonStyle.danger)
        async def confirm_delete(self, interaction: discord.Interaction, button: ui.Button):
            await interaction.response.defer(ephemeral=True)
            vending_data = load_json(VENDING_DATA_FILE)
            affected_vms = []
            for vm_id, vm_data in vending_data.items():
                before_len = len(vm_data.get("products", []))
                vm_data["products"] = [p for p in vm_data.get("products", []) if p["product_id"] != self.product["product_id"]]
                if len(vm_data["products"]) != before_len:
                    affected_vms.append(vm_id)
            save_json(VENDING_DATA_FILE, vending_data)
            if self.bot:
                for v_id in affected_vms:
                    await refresh_vending_panels(self.bot, v_id)
            if os.path.exists(self.product["stock_file"]):
                try:
                    os.remove(self.product["stock_file"])
                except Exception:
                    pass
            await send_v2_response(interaction, build_panel_layout("削除完了", f"商品「{self.product['name']}」を削除しました。", color=discord.Color.green(), footer=PANEL_DEV_TEXT), ephemeral=True)

        @ui.button(label="キャンセル", style=discord.ButtonStyle.secondary)
        async def cancel_delete(self, interaction: discord.Interaction, button: ui.Button):
            await send_v2_response(interaction, build_panel_layout("キャンセル", "商品削除をキャンセルしました。", color=discord.Color.blue(), footer=PANEL_DEV_TEXT), ephemeral=True)

    class EditProductView(ui.View):
        def __init__(self, products: list, vending_machine_id: str, bot: commands.Bot = None):
            super().__init__(timeout=None)
            self.vending_machine_id = vending_machine_id
            self.add_item(VendingMachineCog.ProductSelectForEdit(products, vending_machine_id, bot=bot))

    class ProductSelectForEdit(ui.Select):
        def __init__(self, products: list, vending_machine_id: str, bot: commands.Bot = None):
            self.products = products
            self.vending_machine_id = vending_machine_id
            self.bot = bot
            options = [discord.SelectOption(label=p["name"], value=p["product_id"]) for p in products]
            super().__init__(placeholder="編集する商品を選択...", options=options, custom_id="edit_select")

        async def callback(self, interaction: discord.Interaction):
            product = next((p for p in self.products if p["product_id"] == self.values[0]), None)
            if not product:
                return await interaction.response.send_message("商品が見つかりません。", ephemeral=True)
            await interaction.response.send_modal(VendingMachineCog.EditProductModal(product, self.vending_machine_id, bot=self.bot))

    class EditProductModal(ui.Modal, title="商品情報編集"):
        name_input = ui.TextInput(label="商品名", required=False, max_length=100)
        description_input = ui.TextInput(label="商品説明", style=discord.TextStyle.long, required=False, max_length=1000)
        price_input = ui.TextInput(label="価格", required=False, max_length=10)
        max_order_input = ui.TextInput(label="最大注文数（空欄または0で在庫連動）", required=False, max_length=10)
        emoji_input = ui.TextInput(label="絵文字", required=False, max_length=50)

        def __init__(self, product: dict, vending_machine_id: str, bot: commands.Bot = None):
            super().__init__(timeout=None)
            self.product = product
            self.vending_machine_id = vending_machine_id
            self.bot = bot
            self.name_input.default = product.get("name", "")
            self.description_input.default = product.get("description", "")
            self.price_input.default = str(product.get("price", 0))
            self.max_order_input.default = str(product.get("max_order") or "")
            self.emoji_input.default = product.get("emoji", "")

        async def on_submit(self, interaction: discord.Interaction):
            await interaction.response.defer(ephemeral=True)
            vending_data = load_json(VENDING_DATA_FILE)
            updated_fields = []
            for vm_data in vending_data.values():
                for p in vm_data.get("products", []):
                    if p["product_id"] == self.product["product_id"]:
                        if self.name_input.value.strip():
                            p["name"] = self.name_input.value.strip()
                            updated_fields.append("商品名")
                        if self.description_input.value is not None:
                            p["description"] = self.description_input.value.strip()
                            updated_fields.append("商品説明")
                        if self.price_input.value.strip():
                            new_price = int(self.price_input.value.strip())
                            if new_price >= 0:
                                p["price"] = new_price
                                updated_fields.append("価格")
                        raw_max = self.max_order_input.value.strip()
                        p["max_order"] = None if (not raw_max or int(raw_max) <= 0) else int(raw_max)
                        updated_fields.append("最大注文数")
                        if self.emoji_input.value.strip():
                            p["emoji"] = self.emoji_input.value.strip()
                            updated_fields.append("絵文字")
                        break
            if updated_fields:
                save_json(VENDING_DATA_FILE, vending_data)
                if self.bot:
                    await refresh_vending_panels(self.bot, self.vending_machine_id)
                await send_v2_response(interaction, build_panel_layout("商品情報更新完了", f"商品「{self.product['name']}」を更新しました。", color=discord.Color.green(), footer=PANEL_DEV_TEXT), ephemeral=True)

    # クーポン系・ロール系・PayPay系は既存のまま維持
    class CreateCouponProductModal(ui.Modal, title="クーポン発行設定"):
        coupon_qty_input = ui.TextInput(label="クーポン量（利用可能回数・枚数）", default="1", required=True, max_length=10)
        def __init__(self, vending_machine_id: str, product: dict):
            super().__init__(timeout=300)
            self.vending_machine_id = vending_machine_id
            self.product = product
        async def on_submit(self, interaction: discord.Interaction):
            await interaction.response.defer(ephemeral=True)
            coupon_quantity = int((self.coupon_qty_input.value or "").strip())
            vending_data = load_json(VENDING_DATA_FILE)
            vm = vending_data.get(self.vending_machine_id)
            target_product = next((p for p in vm.get("products", []) if p.get("product_id") == self.product.get("product_id")), self.product)
            discount_amount = max(1, int(target_product.get("price", 0) or 0))
            coupon_data = load_coupon_data()
            coupon_code = generate_coupon_code()
            while coupon_code in coupon_data:
                coupon_code = generate_coupon_code()
            coupon_data[coupon_code] = {"discount": discount_amount, "quantity": coupon_quantity, "owner_id": str(interaction.user.id), "vending_machine_id": self.vending_machine_id, "product_id": target_product.get("product_id"), "product_name": target_product.get("name"), "created_at": str(discord.utils.utcnow())}
            save_coupon_data(coupon_data)
            copy_btn = ui.Button(label="クーポンコピー", style=discord.ButtonStyle.primary, emoji="📋", custom_id=f"coupon_copy_{coupon_code}")
            async def _on_copy(inter: discord.Interaction):
                await inter.response.send_message(coupon_code, ephemeral=True)
            copy_btn.callback = _on_copy
            await send_v2_response(interaction, build_panel_layout("create coupon", "対象商品のクーポンを発行しました。", color=discord.Color.green(), fields=[("クーポン", f"`{coupon_code}`"), ("金額 / クーポン量", f"```{discount_amount}円引き / {coupon_quantity}回分```")], items=[copy_btn], footer=PANEL_DEV_TEXT), ephemeral=True)

    class CouponProductSelect(ui.Select):
        def __init__(self, vending_machine_id: str, products: list):
            self.vending_machine_id = vending_machine_id
            self.products = products
            options = [discord.SelectOption(label=p.get("name", "商品名未設定")[:100], value=p["product_id"], description=f"値段: {p.get('price', 0)}円"[:100], emoji=p.get("emoji")) for p in products][:25]
            super().__init__(placeholder="クーポンを発行する商品を選択...", options=options)
        async def callback(self, interaction: discord.Interaction):
            product = next((p for p in self.products if p["product_id"] == self.values[0]), None)
            await interaction.response.send_modal(VendingMachineCog.CreateCouponProductModal(self.vending_machine_id, product))

    class CouponMachineSelect(ui.Select):
        def __init__(self, user_machines: list):
            options = [discord.SelectOption(label=vm_data.get("name", "名称未設定")[:100], value=vm_id) for vm_id, vm_data in user_machines][:25]
            super().__init__(placeholder="自販機を選択...", options=options)
        async def callback(self, interaction: discord.Interaction):
            await interaction.response.defer(ephemeral=True)
            vm = load_json(VENDING_DATA_FILE).get(self.values[0])
            products = vm.get("products", []) if vm else []
            if not products:
                return await interaction.followup.send("商品が登録されていません。", ephemeral=True)
            await send_v2_response(interaction, build_panel_layout("自販機クーポン作成", "対象商品を選択してください。", color=discord.Color.blue(), items=[VendingMachineCog.CouponProductSelect(self.values[0], products)], footer=PANEL_DEV_TEXT), ephemeral=True)

    @app_commands.command(name="自販機クーポン作成", description="自販機と商品を選んでクーポンを発行します")
    @is_allowed()
    async def vm_create_coupon(self, interaction: discord.Interaction):
        await interaction.response.defer(ephemeral=True)
        user_machines = [(k, v) for k, v in load_json(VENDING_DATA_FILE).items() if isinstance(v, dict) and v.get("owner_id") == str(interaction.user.id)]
        if not user_machines:
            return await interaction.followup.send("操作可能な自販機がありません。", ephemeral=True)
        await send_v2_response(interaction, build_panel_layout("自販機クーポン作成", "自販機を選択してください。", color=discord.Color.blue(), items=[VendingMachineCog.CouponMachineSelect(user_machines)], footer=PANEL_DEV_TEXT), ephemeral=True)

    @app_commands.command(name="クーポン削除", description="作成したクーポンを削除します")
    @is_allowed()
    @app_commands.autocomplete(coupon_code=coupon_autocomplete)
    async def vm_delete_coupon(self, interaction: discord.Interaction, coupon_code: str):
        await interaction.response.defer(ephemeral=True)
        coupon_data = load_coupon_data()
        if coupon_code not in coupon_data or coupon_data[coupon_code].get("owner_id") != str(interaction.user.id):
            return await interaction.followup.send("クーポンが見つかりません。", ephemeral=True)
        del coupon_data[coupon_code]
        save_coupon_data(coupon_data)
        await interaction.followup.send(f"クーポン「{coupon_code}」を削除しました。", ephemeral=True)

    @app_commands.command(name="自販機クーポン一覧", description="作成したクーポン一覧を表示します")
    @is_allowed()
    async def vm_list_coupons(self, interaction: discord.Interaction):
        await interaction.response.defer(ephemeral=True)
        coupon_data = load_coupon_data()
        vending_data = load_json(VENDING_DATA_FILE)
        user_coupons = {k: v for k, v in coupon_data.items() if v.get("owner_id") == str(interaction.user.id)}
        if not user_coupons:
            return await interaction.followup.send("クーポンがありません。", ephemeral=True)
        fields = [(f"コード: {code}", f"```割引: {info['discount']}円 / 残量: {info.get('quantity', 1)}回 / 自販機: {vending_data.get(info.get('vending_machine_id'), {}).get('name', '不明')}```") for code, info in user_coupons.items()]
        await send_v2_response(interaction, build_panel_layout("クーポン一覧", None, color=discord.Color.blue(), fields=fields, footer=PANEL_DEV_TEXT), ephemeral=True)

    @app_commands.command(name="自販機ロール設定", description="購入時に付与するロールを設定します")
    @is_allowed()
    @app_commands.autocomplete(vending_machine_id=vending_machine_autocomplete)
    async def vm_set_role(self, interaction: discord.Interaction, vending_machine_id: str, role: discord.Role):
        await interaction.response.defer(ephemeral=True)
        vm = load_json(VENDING_DATA_FILE).get(vending_machine_id)
        if not vm or vm.get("owner_id") != str(interaction.user.id):
            return await interaction.followup.send("自販機が見つかりません。", ephemeral=True)
        role_data = load_role_assignment_data()
        role_data[vending_machine_id] = {"role_id": role.id, "guild_id": interaction.guild.id}
        save_role_assignment_data(role_data)
        await interaction.followup.send(f"ロール {role.mention} を設定しました。", ephemeral=True)

    @app_commands.command(name="paypayアカウント一覧", description="PayPayアカウントの一覧を表示します")
    @is_allowed()
    async def paypay_account_list(self, interaction: discord.Interaction):
        await interaction.response.defer(ephemeral=True)
        if not interaction.guild:
            return await interaction.followup.send("サーバー内で実行してください。", ephemeral=True)
        paypay_data = load_paypay_data()
        guild_member_ids = {str(m.id) for m in interaction.guild.members}
        is_owner = interaction.user.id == BOT_OWNER_ID
        server_paypay = {uid: creds for uid, creds in paypay_data.items() if uid in guild_member_ids and (is_owner or uid == str(interaction.user.id))}
        if not server_paypay:
            return await interaction.followup.send("表示できるPayPayアカウントがありません。", ephemeral=True)
        for index, (user_id, credentials) in enumerate(server_paypay.items(), start=1):
            masked_phone = mask_phone_number(credentials.get("phone", "不明"))
            acc_layout = build_panel_layout(f"{index}. <@{user_id}>", None, color=discord.Color.blue(), fields=[("電話番号", f"```{masked_phone}```")], footer=PANEL_DEV_TEXT)
            await interaction.followup.send(view=acc_layout, ephemeral=True, allowed_mentions=NO_PING)

    @app_commands.command(name="paypayログアウト", description="自分が登録したPayPayアカウントを削除します")
    @is_allowed()
    async def paypay_logout(self, interaction: discord.Interaction):
        await interaction.response.defer(ephemeral=True)
        paypay_data = load_paypay_data()
        user_id_str = str(interaction.user.id)
        if user_id_str not in paypay_data:
            return await interaction.followup.send("あなたはPayPayアカウントを登録していません。", ephemeral=True)
        del paypay_data[user_id_str]
        save_paypay_data(paypay_data)
        await interaction.followup.send("登録していたPayPayアカウントを削除しました。", ephemeral=True)


async def send_stock_notification_embed(interaction: discord.Interaction, vending_machine_id: str | None, product: dict, added_count: int):
    """在庫追加通知を通常の埋め込み（Embed）形式で送信する"""
    try:
        if not interaction.guild:
            return
        notif_data = load_stock_notification_data()
        by_vm = notif_data.get("by_vm") or {}
        info = by_vm.get(vending_machine_id) if vending_machine_id else None
        if not info:
            panels = notif_data.get("panels") or {}
            info = next((p for p in panels.values() if isinstance(p, dict) and p.get("guild_id") == interaction.guild.id), None)
        if not info:
            return

        channel = interaction.guild.get_channel(int(info.get("channel_id", 0) or 0))
        role = interaction.guild.get_role(int(info.get("role_id", 0) or 0))
        if not channel or not role:
            return

        embed = discord.Embed(
            title="在庫追加",
            description=f"・{product.get('name', '不明')} {added_count}個",
            color=discord.Color.green(),
        )
        await channel.send(
            content=role.mention,
            embed=embed,
            allowed_mentions=PING_USERS_ROLES,
        )
    except Exception as e:
        print(f"在庫追加通知送信エラー: {e}")


async def setup(bot):
    await bot.add_cog(VendingMachineCog(bot))